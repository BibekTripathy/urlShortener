"""Regression tests for the independent review of M7 (see results/DEVLOG.md, "M7 review").

Each test reproduces one finding: it failed before the fix.
- the cache refill race (a redirect that missed the cache re-adding a pre-edit entry);
- a rescan flag on the OLD URL surviving a concurrent URL edit;
- rate-limited requests still spending Safe Browsing quota;
- IPv6 unlock attempts getting one rate-limit bucket per address;
- the use reservation trusting a stale cache entry;
- RedisCache set / add / unreadable values.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from conftest import link_id, login_as, make_client, make_settings
from fakeredis import FakeAsyncRedis
from sqlalchemy import select, update

from app import protect, service, threats
from app.cache import CachedLink, RedisCache, link_key
from app.models import Link, ThreatUrl
from app.threat_feeds import normalize_url, url_hash

LINKS = "/api/v1/links"
HOST = "sho.rt"  # make_settings' BASE_URL host


@asynccontextmanager
async def client(tmp_path, backend: str, **overrides):
    redis = FakeAsyncRedis() if backend == "redis" else None
    settings = make_settings(tmp_path, click_flush_seconds=3600, **overrides)
    async with make_client(settings, redis=redis) as c:
        await login_as(c)
        yield c


async def create(c, alias: str, **extra) -> None:
    r = await c.post(LINKS, json={"url": f"https://example.com/{alias}", "alias": alias, **extra})
    assert r.status_code == 201, r.text


@asynccontextmanager
async def paused_miss(cache, monkeypatch):
    """Make the next cache-miss fill (resolve.live_entry -> cache.add) wait until the test
    lets it go: the visitor has read the row and closed its session, and is about to cache
    what it read. This is the window in which a concurrent change used to be undone.
    (Pausing inside the DB read instead would hold SQLite's read lock and block the change;
    Postgres readers don't block writers.)"""
    real = cache.add
    has_read, release = asyncio.Event(), asyncio.Event()

    async def slow(key, entry):
        has_read.set()
        await release.wait()
        await real(key, entry)

    monkeypatch.setattr(cache, "add", slow)
    try:
        yield has_read, release
    finally:
        release.set()


async def race(c, monkeypatch, code: str, change) -> int:
    """A visitor misses the cache and reads the link; `change()` commits meanwhile; the
    visitor's request then finishes. Returns the status the NEXT visitor gets."""
    cache = c.app.state.cache
    await cache.delete(link_key(HOST, code))
    async with paused_miss(cache, monkeypatch) as (has_read, release):
        visit = asyncio.create_task(c.get(f"/{code}"))
        await has_read.wait()
        await change()
        release.set()
        first = await visit
    # The in-flight visit was decided on the pre-change row: that one is fine (it was
    # linearized before the change). What matters is that it didn't re-cache that state.
    assert first.status_code == 302
    return (await c.get(f"/{code}")).status_code


# --- 1. the cache refill race ----------------------------------------------------------------

@pytest.mark.parametrize("backend", ["memory", "redis"])
async def test_password_added_during_a_cache_miss_is_not_undone(tmp_path, monkeypatch, backend):
    async with client(tmp_path, backend) as c:
        await create(c, "race1")

        async def add_password():
            r = await c.patch(f"{LINKS}/race1", json={"password": "hunter22"})
            assert r.status_code == 200 and r.json()["has_password"] is True

        assert await race(c, monkeypatch, "race1", add_password) == 200  # the unlock form


@pytest.mark.parametrize("backend", ["memory", "redis"])
async def test_limit_added_during_a_cache_miss_is_enforced(tmp_path, monkeypatch, backend):
    async with client(tmp_path, backend) as c:
        await create(c, "race2")

        async def add_limit():
            assert (await c.patch(f"{LINKS}/race2", json={"max_clicks": 1})).status_code == 200

        assert await race(c, monkeypatch, "race2", add_limit) == 302  # spends the one use
        assert (await c.get("/race2")).status_code == 410


@pytest.mark.parametrize("backend", ["memory", "redis"])
async def test_delete_during_a_cache_miss_is_not_undone(tmp_path, monkeypatch, backend):
    async with client(tmp_path, backend) as c:
        await create(c, "race3")

        async def delete():
            assert (await c.delete(f"{LINKS}/race3")).status_code == 204

        assert await race(c, monkeypatch, "race3", delete) == 410


async def test_rescan_flag_during_a_cache_miss_is_not_undone(tmp_path, monkeypatch):
    async with client(tmp_path, "redis") as c:
        await create(c, "race4")

        async def rescan():
            async with c.app.state.db.sessionmaker() as s:
                s.add(ThreatUrl(url_hash=url_hash(normalize_url("https://example.com/race4")),
                                source="urlhaus", threat="malware_download",
                                fetched_at=datetime.now(UTC)))
                await s.commit()
            summary = await threats.refresh_and_rescan(c.app.state.ctx)
            assert summary["flagged"] == 1

        assert await race(c, monkeypatch, "race4", rescan) == 403
        entry = await c.app.state.cache.get(link_key(HOST, "race4"))
        assert entry is not None and entry.flagged


async def test_redirect_miss_fills_an_empty_key_only(tmp_path):
    async with client(tmp_path, "redis") as c:
        await create(c, "fill1")
        key = link_key(HOST, "fill1")
        await c.app.state.cache.delete(key)
        assert (await c.get("/fill1")).status_code == 302  # miss: fills the empty key
        assert (await c.app.state.cache.get(key)).url == "https://example.com/fill1"


# --- 2. a rescan flag on the old URL vs a concurrent URL edit --------------------------------

async def test_url_edit_clears_a_flag_committed_after_the_row_was_loaded(tmp_path):
    async with client(tmp_path, "memory") as c:
        await create(c, "cas1")
        db = c.app.state.db
        async with db.sessionmaker() as edit_session:
            link = await edit_session.scalar(select(Link).where(Link.code == "cas1"))
            assert link.flagged_at is None  # what the PATCH saw when it loaded the row
            # End the read transaction (SQLite would otherwise keep a read lock and block
            # the rescan's write). expire_on_commit=False keeps the loaded, now stale state.
            await edit_session.commit()
            # Meanwhile (during the PATCH's threat check) a rescan flags the OLD URL.
            async with db.sessionmaker() as rescan:
                await rescan.execute(
                    update(Link).where(Link.id == link.id)
                    .values(flagged_at=datetime.now(UTC), flag_reason="URLhaus: malware_download")
                )
                await rescan.commit()
            await service.update_link(edit_session, link, {"url": "https://example.org/new"})
        async with db.sessionmaker() as s:
            row = await s.get(Link, link.id)
        assert (row.url, row.flagged_at, row.flag_reason) == ("https://example.org/new", None, None)


# --- 3. Safe Browsing quota: rate-limited requests make no lookup ----------------------------

class CountingTransport:
    def __init__(self) -> None:
        self.calls = 0

    def handler(self, request):
        import httpx

        self.calls += 1
        return httpx.Response(200, json={})


async def test_rate_limited_bulk_and_patch_make_no_safe_browsing_call(tmp_path):
    import httpx

    sb = CountingTransport()
    settings = make_settings(tmp_path, safe_browsing_api_key="g", rate_limit_per_minute=2)
    async with make_client(
        settings, http=httpx.AsyncClient(transport=httpx.MockTransport(sb.handler))
    ) as c:
        await login_as(c)
        await create(c, "quota1")  # budget 1 of 2, one lookup
        r = await c.patch(f"{LINKS}/quota1", json={"url": "https://example.org/b"})
        assert r.status_code == 200  # budget 2 of 2, one lookup
        assert sb.calls == 2
        # Budget spent: neither request may cost a Safe Browsing call now.
        r = await c.post(f"{LINKS}/bulk", json={"items": [{"url": "https://example.net/x"}]})
        assert r.json()["results"][0]["error"]["status"] == 429
        r = await c.patch(f"{LINKS}/quota1", json={"url": "https://example.org/c"})
        assert r.status_code == 429
        assert sb.calls == 2
        # A PATCH without a URL change needs no lookup and isn't rate limited.
        assert (await c.patch(f"{LINKS}/quota1", json={"max_clicks": 5})).status_code == 200


async def test_bulk_keeps_item_order_and_scans_only_accepted_items(tmp_path, monkeypatch):
    calls: list[list[str]] = []
    real = threats.scan_urls

    async def spy(ctx, urls):
        calls.append(list(urls))
        return await real(ctx, urls)

    monkeypatch.setattr(threats, "scan_urls", spy)
    async with client(tmp_path, "memory", rate_limit_per_minute=2) as c:
        items = [{"url": ""}, {"url": "https://a.example/"}, {"url": "https://b.example/"},
                 {"url": "https://c.example/"}]
        body = (await c.post(f"{LINKS}/bulk", json={"items": items})).json()
        assert [(x["index"], x["ok"]) for x in body["results"]] == [
            (0, False), (1, True), (2, True), (3, False)]
        assert body["results"][3]["error"]["status"] == 429
        assert calls == [["https://a.example/", "https://b.example/"]]


# --- 4. IPv6 unlock buckets ------------------------------------------------------------------

@pytest.mark.parametrize(("ip", "bucket"), [
    ("203.0.113.7", "203.0.113.7"),
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
    ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),
    ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
    ("::ffff:198.51.100.4", "198.51.100.4"),  # IPv4-mapped: the IPv4 address
    ("unknown", "unknown"),
])
def test_ip_bucket(ip, bucket):
    assert protect.ip_bucket(ip) == bucket


async def test_unlock_attempts_from_one_ipv6_64_share_a_bucket(tmp_path):
    # VERCEL=true so client_ip() reads X-Real-IP; it also switches table creation off.
    async with client(tmp_path, "memory", login_rate_limit_per_minute=2, vercel=True,
                      auto_create_tables=True) as c:
        await create(c, "ipv6", password="hunter22")
        statuses = []
        for suffix in ("1", "2", "3"):  # three addresses, one /64
            r = await c.post("/ipv6", data={"password": "wrong-one"},
                             headers={"X-Real-IP": f"2001:db8:5:6::{suffix}"})
            statuses.append(r.status_code)
        assert statuses == [401, 401, 429]
        r = await c.post("/ipv6", data={"password": "hunter22"},
                         headers={"X-Real-IP": "2001:db8:5:7::1"})  # another /64
        assert r.status_code == 303


# --- 8. the use reservation doesn't trust a stale cache entry --------------------------------

@pytest.mark.parametrize("column", ["password", "flag"])
async def test_reservation_refuses_when_the_db_disagrees_with_the_cache(tmp_path, column):
    async with client(tmp_path, "memory") as c:
        await create(c, "stale1", max_clicks=5)
        assert (await c.get("/stale1")).status_code == 302  # cached as limited, plain
        values = (
            {"password_hash": "argon2-hash"} if column == "password"
            else {"flagged_at": datetime.now(UTC), "flag_reason": "URLhaus: x"}
        )
        async with c.app.state.db.sessionmaker() as s:  # behind the cache's back
            await s.execute(update(Link).where(Link.code == "stale1").values(**values))
            await s.commit()
        assert (await c.get("/stale1")).status_code == 410  # fails closed, no redirect
        async with c.app.state.db.sessionmaker() as s:
            row = await s.get(Link, await link_id(c.app, "stale1"))
        assert row.uses == 1  # the refused visit spent nothing


# --- RedisCache: set / add / unreadable values -----------------------------------------------

async def test_redis_add_never_overwrites_and_set_does():
    r = FakeAsyncRedis()
    c = RedisCache(r, ttl=60)
    await c.add("k", CachedLink("https://old", None, 1))
    await c.add("k", CachedLink("https://stale", None, 1))
    assert (await c.get("k")).url == "https://old"
    await c.set("k", CachedLink("https://new", None, 1, protected=True))
    assert await c.get("k") == CachedLink("https://new", None, 1, protected=True)
    assert 0 < await r.ttl("l2:k") <= 60


async def test_redis_set_drops_the_legacy_key():
    r = FakeAsyncRedis()
    await r.set("l:k", '["https://old", null, 1]')
    await RedisCache(r, ttl=60).set("k", CachedLink("https://new", None, 1))
    assert await r.exists("l:k") == 0  # the old release re-reads the database too


async def test_redis_unreadable_value_is_dropped_so_a_miss_can_refill_it():
    r = FakeAsyncRedis()
    c = RedisCache(r, ttl=60)
    await r.set("l2:k", "not json")
    assert await c.get("k") is None
    await c.add("k", CachedLink("https://x", None, 1))
    assert (await c.get("k")).url == "https://x"
