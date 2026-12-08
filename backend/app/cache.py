"""Redirect cache: Redis when configured, otherwise an in-process LRU.

Keys are `host:code` (see link_key): the same code on two domains is two entries.

Value format v2 (M7). An entry is a `CachedLink`: the URL plus the facts a redirect needs
to decide *without* the database whether this is a plain 302 (and, for the Go redirector,
whether it may serve it at all). In Redis it is a JSON object under `l2:{host}:{code}`:

    {"u": url | null, "e": expires_at as epoch seconds | null, "id": link_id | null,
     "f": flagged, "p": password protected, "m": max-clicks limited}

Why a NEW key prefix (`l2:` instead of `l:`): Redis is shared with the previous release
while a deploy rolls out (and with every Vercel preview). The old code unpacks `l:` values
as a 3-element JSON list and would crash on an object. Keeping the formats under different
keys means neither version ever reads the other's values. Writes after a change (`set`)
and deletes remove the `l:` key too, so an edit made through the new code is also seen by
old code that still caches under `l:`.

Two kinds of writes, and why (the refill race):
- `add` (set-if-absent) is what a redirect does after a cache MISS. It read the link from
  the database a moment ago, and that copy may already be stale: an edit (a new password,
  a click limit, a delete) can commit in between. Plain SET would put the pre-edit entry
  back right after the edit's own cache write, and serve it for the whole TTL.
- `set` (overwrite) is what code that CHANGED a link does after its commit: it writes the
  link's new state. Because the miss path never overwrites an existing key, the post-commit
  `set` always wins over an in-flight miss, whichever order they finish in.
"""

import json
import time
from collections import OrderedDict
from datetime import UTC, datetime
from typing import NamedTuple, Protocol

PREFIX = "l2:"
LEGACY_PREFIX = "l:"  # v1 entries ([url, iso_expiry, id]) written by releases before M7


class CachedLink(NamedTuple):
    """A tuple on purpose: `entry[0]` is still the URL, as with the v1 3-tuples.

    The three flags default to False, so `CachedLink(url, exp, id)` is a plain link."""

    url: str | None  # None = tombstone (the link was deleted: 410 Gone)
    expires_at: datetime | None
    link_id: int | None
    flagged: bool = False  # on a threat feed: serve the "link disabled" page
    protected: bool = False  # has a password: serve the unlock form
    limited: bool = False  # has max_clicks: every redirect reserves a use in the DB

    @property
    def plain(self) -> bool:
        """A redirect that needs nothing but the URL (the Go fast path serves only these)."""
        return not (self.flagged or self.protected or self.limited)


TOMBSTONE = CachedLink(None, None, None)
CacheEntry = CachedLink  # old name, kept for readability in signatures


def link_key(host: str, code: str) -> str:
    return f"{host}:{code}"


class Cache(Protocol):
    async def get(self, code: str) -> CachedLink | None: ...
    async def set(self, code: str, entry: CachedLink) -> None: ...
    async def add(self, code: str, entry: CachedLink) -> None: ...  # only if absent
    async def delete(self, code: str) -> None: ...
    async def delete_prefix(self, prefix: str) -> None: ...
    async def close(self) -> None: ...


def _epoch(dt: datetime | None) -> float | None:
    if dt is None:
        return None
    if dt.tzinfo is None:  # SQLite hands back naive datetimes; they are UTC
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def _dump(entry: CachedLink) -> str:
    return json.dumps(
        {
            "u": entry.url,
            "e": _epoch(entry.expires_at),
            "id": entry.link_id,
            "f": entry.flagged,
            "p": entry.protected,
            "m": entry.limited,
        },
        separators=(",", ":"),
    )


def _load(raw: str | bytes) -> CachedLink | None:
    """Parse a v2 value. Anything unreadable is treated as a cache miss (None) rather than
    an error: the cache is only an optimization, and the redirect then reloads the link
    from the database and overwrites the bad value."""
    try:
        d = json.loads(raw)
        e = d.get("e")
        return CachedLink(
            d.get("u"),
            datetime.fromtimestamp(e, UTC) if e is not None else None,
            d.get("id"),
            bool(d.get("f")),
            bool(d.get("p")),
            bool(d.get("m")),
        )
    except (ValueError, TypeError, AttributeError, OverflowError, OSError):
        return None


class MemoryCache:
    def __init__(self, max_items: int, ttl: int) -> None:
        self._data: OrderedDict[str, tuple[float, CachedLink]] = OrderedDict()
        self.max_items, self.ttl = max_items, ttl

    async def get(self, code: str) -> CachedLink | None:
        item = self._data.get(code)
        if item is None:
            return None
        stored_at, entry = item
        if time.monotonic() - stored_at > self.ttl:
            self._data.pop(code, None)
            return None
        self._data.move_to_end(code)
        return entry

    async def set(self, code: str, entry: CachedLink) -> None:
        self._data[code] = (time.monotonic(), entry)
        self._data.move_to_end(code)
        while len(self._data) > self.max_items:
            self._data.popitem(last=False)

    async def add(self, code: str, entry: CachedLink) -> None:
        # get() also drops an expired entry, so "absent" includes "expired".
        if await self.get(code) is None:
            await self.set(code, entry)

    async def delete(self, code: str) -> None:
        self._data.pop(code, None)

    async def delete_prefix(self, prefix: str) -> None:
        for key in [k for k in self._data if k.startswith(prefix)]:
            del self._data[key]

    async def close(self) -> None:
        self._data.clear()


def _glob_escape(text: str) -> str:
    return "".join("\\" + c if c in "*?[]\\" else c for c in text)


class RedisCache:
    def __init__(self, redis, ttl: int) -> None:
        self._r, self.ttl = redis, ttl

    async def get(self, code: str) -> CachedLink | None:
        raw = await self._r.get(PREFIX + code)
        if not raw:
            return None
        entry = _load(raw)
        if entry is None:
            # Unreadable: drop it, or the miss path's set-if-absent could never replace it.
            await self._r.delete(PREFIX + code)
        return entry

    async def set(self, code: str, entry: CachedLink) -> None:
        # One round trip (a pipeline, not a transaction): the new v2 entry, and the old
        # release's v1 key dropped so it re-reads the database too.
        async with self._r.pipeline(transaction=False) as pipe:
            pipe.set(PREFIX + code, _dump(entry), ex=self.ttl)
            pipe.delete(LEGACY_PREFIX + code)
            await pipe.execute()

    async def add(self, code: str, entry: CachedLink) -> None:
        # SET NX: never overwrites what a writer (or another miss) already stored.
        await self._r.set(PREFIX + code, _dump(entry), ex=self.ttl, nx=True)

    async def delete(self, code: str) -> None:
        # One round trip for both formats: old code still caching under `l:` (during a
        # rollout, or a preview deployment on the same Redis) re-reads the DB as well.
        await self._r.delete(PREFIX + code, LEGACY_PREFIX + code)

    async def delete_prefix(self, prefix: str) -> None:
        # Rare (a custom domain was deleted), so a SCAN over the link keys is fine.
        for key_prefix in (PREFIX, LEGACY_PREFIX):
            pattern = key_prefix + _glob_escape(prefix) + "*"
            batch = []
            async for key in self._r.scan_iter(match=pattern, count=500):
                batch.append(key)
                if len(batch) >= 500:
                    await self._r.delete(*batch)
                    batch = []
            if batch:
                await self._r.delete(*batch)

    async def close(self) -> None:
        await self._r.aclose()
