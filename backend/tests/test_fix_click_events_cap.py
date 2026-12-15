"""Bug 5b (Python side): the Redis click-event list is capped, so a stopped flusher (or
CLICK_MODE=direct with the redirector still pushing) cannot grow it without bound."""

import logging

from conftest import make_client, make_settings
from fakeredis import FakeAsyncRedis

from app.clicks import EVENTS, ClickEvent, RedisClickBuffer


async def test_list_keeps_the_newest_events_and_counters_stay_exact(caplog):
    redis = FakeAsyncRedis()
    buf = RedisClickBuffer(redis, 3)
    with caplog.at_level(logging.WARNING, logger="app.clicks"):
        for i in range(1, 6):
            await buf.record(ClickEvent(7, device="desktop", source=f"s{i}"))
        assert await redis.llen(EVENTS) == 3
        assert await buf.pending(7) == 5  # links.clicks totals stay exact
    dropped = [r for r in caplog.records if "dropp" in r.getMessage()]
    assert len(dropped) == 1 and dropped[0].levelno == logging.WARNING
    assert buf.dropped_total == 2

    batch = await buf.drain()
    assert [e.source for e in batch.events] == ["s3", "s4", "s5"]  # newest, in order
    assert batch.counts == {7: 5}
    assert await redis.llen(EVENTS) == 0


async def test_bots_are_stored_but_not_counted_and_cap_still_applies():
    buf = RedisClickBuffer(FakeAsyncRedis(), 2)
    for _ in range(4):
        await buf.record(ClickEvent(1, device="bot"))
    assert await buf.pending(1) == 0
    batch = await buf.drain()
    assert len(batch.events) == 2 and batch.counts == {}


async def test_under_the_cap_nothing_is_dropped_or_logged(caplog):
    buf = RedisClickBuffer(FakeAsyncRedis(), 3)
    with caplog.at_level(logging.WARNING, logger="app.clicks"):
        for _ in range(3):
            await buf.record(ClickEvent(1))
    assert buf.dropped_total == 0
    assert not [r for r in caplog.records if "dropp" in r.getMessage()]
    assert len((await buf.drain()).events) == 3


async def test_warning_is_throttled_to_one_per_minute(caplog, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("app.clicks.time.monotonic", lambda: now[0])
    buf = RedisClickBuffer(FakeAsyncRedis(), 1)
    with caplog.at_level(logging.WARNING, logger="app.clicks"):
        for _ in range(4):  # 3 dropped; only the first drop warns (the rest within 60 s)
            await buf.record(ClickEvent(1))
        now[0] += 61
        await buf.record(ClickEvent(1))  # a 4th drop, after 60 s: warns with the 3 unreported
    msgs = [r.getMessage() for r in caplog.records if "dropp" in r.getMessage()]
    assert len(msgs) == 2
    assert "dropped 1 " in msgs[0] and "dropped 3 " in msgs[1]


def test_default_max_is_100_000_and_comes_from_settings(tmp_path):
    assert make_settings(tmp_path).click_events_max == 100_000
    assert RedisClickBuffer(FakeAsyncRedis()).max_events == 100_000


async def test_create_app_passes_the_setting_to_the_redis_buffer(tmp_path):
    settings = make_settings(tmp_path, click_events_max=42)
    async with make_client(settings, redis=FakeAsyncRedis()) as c:
        assert c.app.state.ctx.clicks.max_events == 42
