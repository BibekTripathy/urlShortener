"""Bug 1: with several instances and no shared Redis, the in-process redirect cache must
expire quickly, or an edit/delete made on one instance is invisible to the others for up
to CACHE_TTL_SECONDS (a deleted link keeps redirecting, a new password is bypassed)."""

import asyncio
import logging

from conftest import login_as, make_client, make_settings

LINKS = "/api/v1/links"
TTL = 1


def multi_settings(tmp_path, **overrides):
    return make_settings(
        tmp_path, workers=2, memory_cache_ttl_multi_seconds=TTL, cache_ttl_seconds=3600,
        **overrides,
    )


async def test_other_instance_stops_serving_a_stale_plain_entry(tmp_path):
    settings = multi_settings(tmp_path)
    async with make_client(settings) as a, make_client(settings) as b:  # one shared DB file
        await login_as(a)
        r = await a.post(LINKS, json={"url": "https://example.com/x", "alias": "stale"})
        assert r.status_code == 201, r.text

        r = await b.get("/stale")  # B caches the plain entry
        assert r.status_code in (302, 307)
        assert r.headers["location"] == "https://example.com/x"

        r = await a.patch(f"{LINKS}/stale", json={"password": "s3cret pass"})
        assert r.status_code == 200, r.text

        # Within the TTL B may still serve the old entry; once it has passed B must not.
        await asyncio.sleep(TTL + 0.2)
        r = await b.get("/stale")
        assert r.status_code == 200, "instance B still redirects past the new password"
        assert "location" not in r.headers


async def test_vercel_without_redis_also_uses_the_short_ttl(tmp_path):
    settings = make_settings(
        tmp_path, vercel=True, auto_create_tables=True, memory_cache_ttl_multi_seconds=7
    )
    async with make_client(settings) as c:
        assert c.app.state.ctx.cache.ttl == 7


async def test_workers_without_redis_uses_the_short_ttl_and_warns_once(tmp_path, caplog):
    settings = make_settings(tmp_path, workers=4, memory_cache_ttl_multi_seconds=5)
    with caplog.at_level(logging.WARNING, logger="app.main"):
        async with make_client(settings) as c:
            assert c.app.state.ctx.cache.ttl == 5
    warnings = [r for r in caplog.records if "per instance" in r.getMessage()]
    assert len(warnings) == 1
    assert "short" in warnings[0].getMessage()
    assert warnings[0].levelno == logging.WARNING


async def test_single_process_keeps_cache_ttl_and_does_not_warn(tmp_path, caplog):
    settings = make_settings(tmp_path, cache_ttl_seconds=1234)
    with caplog.at_level(logging.WARNING, logger="app.main"):
        async with make_client(settings) as c:
            assert c.app.state.ctx.cache.ttl == 1234
    assert not [r for r in caplog.records if "per instance" in r.getMessage()]


async def test_redis_keeps_its_ttl_and_does_not_warn(tmp_path, caplog):
    from fakeredis import FakeAsyncRedis

    settings = make_settings(tmp_path, workers=4, cache_ttl_seconds=1234)
    with caplog.at_level(logging.WARNING, logger="app.main"):
        async with make_client(settings, redis=FakeAsyncRedis()) as c:
            assert c.app.state.ctx.cache.ttl == 1234
    assert not [r for r in caplog.records if "per instance" in r.getMessage()]


def test_settings_defaults(tmp_path):
    s = make_settings(tmp_path)
    assert s.workers == 1
    assert s.memory_cache_ttl_multi_seconds == 5


def test_workers_is_read_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKERS", "4")
    assert make_settings(tmp_path).workers == 4
