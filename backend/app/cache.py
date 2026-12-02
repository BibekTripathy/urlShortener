"""Redirect cache: Redis when configured, otherwise an in-process LRU.

Keys are `host:code` (see link_key): the same code on two domains is two entries."""

import json
import time
from collections import OrderedDict
from datetime import datetime
from typing import Protocol

# (url, expires_at, link_id). A url of None is a tombstone: the link was deleted (410 Gone).
CacheEntry = tuple[str | None, datetime | None, int | None]
TOMBSTONE: CacheEntry = (None, None, None)


def link_key(host: str, code: str) -> str:
    return f"{host}:{code}"


class Cache(Protocol):
    async def get(self, code: str) -> CacheEntry | None: ...
    async def set(self, code: str, entry: CacheEntry) -> None: ...
    async def delete(self, code: str) -> None: ...
    async def delete_prefix(self, prefix: str) -> None: ...
    async def close(self) -> None: ...


def _dump(entry: CacheEntry) -> str:
    url, exp, link_id = entry
    return json.dumps([url, exp.isoformat() if exp else None, link_id])


def _load(raw: str | bytes) -> CacheEntry:
    url, exp, link_id = json.loads(raw)
    return url, datetime.fromisoformat(exp) if exp else None, link_id


class MemoryCache:
    def __init__(self, max_items: int, ttl: int) -> None:
        self._data: OrderedDict[str, tuple[float, CacheEntry]] = OrderedDict()
        self.max_items, self.ttl = max_items, ttl

    async def get(self, code: str) -> CacheEntry | None:
        item = self._data.get(code)
        if item is None:
            return None
        stored_at, entry = item
        if time.monotonic() - stored_at > self.ttl:
            self._data.pop(code, None)
            return None
        self._data.move_to_end(code)
        return entry

    async def set(self, code: str, entry: CacheEntry) -> None:
        self._data[code] = (time.monotonic(), entry)
        self._data.move_to_end(code)
        while len(self._data) > self.max_items:
            self._data.popitem(last=False)

    async def delete(self, code: str) -> None:
        self._data.pop(code, None)

    async def delete_prefix(self, prefix: str) -> None:
        for key in [k for k in self._data if k.startswith(prefix)]:
            del self._data[key]

    async def close(self) -> None:
        self._data.clear()


class RedisCache:
    def __init__(self, redis, ttl: int) -> None:
        self._r, self.ttl = redis, ttl

    async def get(self, code: str) -> CacheEntry | None:
        raw = await self._r.get(f"l:{code}")
        return _load(raw) if raw else None

    async def set(self, code: str, entry: CacheEntry) -> None:
        await self._r.set(f"l:{code}", _dump(entry), ex=self.ttl)

    async def delete(self, code: str) -> None:
        await self._r.delete(f"l:{code}")

    async def delete_prefix(self, prefix: str) -> None:
        # Rare (a custom domain was deleted), so a SCAN over the link keys is fine.
        pattern = "l:" + "".join("\\" + c if c in "*?[]\\" else c for c in prefix) + "*"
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
