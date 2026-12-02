"""M2 click analytics: UA bucketing, click rows on redirect, stats endpoint."""

from datetime import UTC, datetime, time, timedelta

import pytest
from conftest import link_id, login_as, make_client
from sqlalchemy import select

from app.clicks import flush
from app.models import Click, Link
from app.useragent import parse_ua

CHROME_WIN = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
IPHONE_SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)


@pytest.mark.parametrize(
    ("ua", "expected"),
    [
        (CHROME_WIN, ("desktop", "Chrome", "Windows")),
        (("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
         "Version/18.1 Safari/605.1.15"), ("desktop", "Safari", "macOS")),
        ("Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
         ("desktop", "Firefox", "Linux")),
        (("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"), ("desktop", "Edge", "Windows")),
        (("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/131.0.0.0 Safari/537.36 OPR/115.0.0.0"), ("desktop", "Opera", "Windows")),
        (("Mozilla/5.0 (X11; CrOS x86_64 14541.0.0) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/131.0.0.0 Safari/537.36"), ("desktop", "Chrome", "ChromeOS")),
        (IPHONE_SAFARI, ("mobile", "Safari", "iOS")),
        (("Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
         "(KHTML, like Gecko) CriOS/131.0.6778.73 Mobile/15E148 Safari/604.1"),
         ("mobile", "Chrome", "iOS")),
        (("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/131.0.0.0 Mobile Safari/537.36"), ("mobile", "Chrome", "Android")),
        (("Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) "
         "SamsungBrowser/26.0 Chrome/122.0.0.0 Mobile Safari/537.36"),
         ("mobile", "Samsung Internet", "Android")),
        ("Mozilla/5.0 (Android 14; Mobile; rv:133.0) Gecko/133.0 Firefox/133.0",
         ("mobile", "Firefox", "Android")),
        (("Mozilla/5.0 (iPad; CPU OS 17_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
         "Version/17.6 Mobile/15E148 Safari/604.1"), ("tablet", "Safari", "iOS")),
        (("Mozilla/5.0 (Linux; Android 13; SM-X700) AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/131.0.0.0 Safari/537.36"), ("tablet", "Chrome", "Android")),
        ("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
         ("bot", "Other", "Other")),
        (("Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X Build/MMB29P) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36 (compatible; Googlebot/2.1; "
         "+http://www.google.com/bot.html)"), ("bot", "Chrome", "Android")),
        ("Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)", ("bot", "Other", "Other")),
        ("facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
         ("bot", "Other", "Other")),
        ("Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)",
         ("bot", "Other", "Other")),
        ("Twitterbot/1.0", ("bot", "Other", "Other")),
        ("WhatsApp/2.23.20.0", ("bot", "Other", "Other")),
        (("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "HeadlessChrome/131.0.0.0 Safari/537.36"), ("bot", "Chrome", "Linux")),
        ("curl/8.5.0", ("other", "Other", "Other")),
        ("python-httpx/0.28.1", ("other", "Other", "Other")),
        ("", ("other", "Other", "Other")),
        (None, ("other", "Other", "Other")),
    ],
)
def test_parse_ua(ua, expected):
    assert tuple(parse_ua(ua)) == expected


async def _new_link(client, alias: str | None = None) -> str:
    body = {"url": "https://example.com/x"} | ({"alias": alias} if alias else {})
    r = await client.post("/api/v1/links", json=body)
    assert r.status_code == 201, r.text
    return r.json()["code"]


async def _rows(client) -> list[Click]:
    async with client.app.state.db.sessionmaker() as s:
        return list(await s.scalars(select(Click).order_by(Click.id)))


async def _flush(client) -> int:
    return await flush(client.app.state.clicks, client.app.state.db.sessionmaker)


async def test_redirect_records_click_row(auth_client):
    code = await _new_link(auth_client)
    r = await auth_client.get(
        f"/{code}?src=Newsletter",
        headers={"User-Agent": IPHONE_SAFARI, "Referer": "https://t.co/abc?x=1"},
    )
    assert r.status_code == 302 and r.headers["location"] == "https://example.com/x"
    assert await _rows(auth_client) == []  # redirect returned before anything was written
    assert await _flush(auth_client) == 1

    [row] = await _rows(auth_client)
    assert (row.referrer_host, row.device, row.browser, row.os, row.source) == (
        "t.co", "mobile", "Safari", "iOS", "newsletter"
    )
    async with auth_client.app.state.db.sessionmaker() as s:
        link = (await s.scalars(select(Link).where(Link.code == code))).one()
    assert row.link_id == link.id and link.clicks == 1
    assert abs(row.ts.replace(tzinfo=UTC) - datetime.now(UTC)) < timedelta(minutes=1)


async def test_click_without_referrer_or_bad_source(auth_client):
    code = await _new_link(auth_client)
    await auth_client.get(f"/{code}?src=<script>", headers={"User-Agent": CHROME_WIN})
    await _flush(auth_client)
    [row] = await _rows(auth_client)
    assert (row.referrer_host, row.source, row.device) == (None, None, "desktop")


async def test_bot_recorded_but_not_counted(auth_client):
    code = await _new_link(auth_client)
    await auth_client.get(f"/{code}", headers={"User-Agent": "Twitterbot/1.0"})
    await auth_client.get(f"/{code}", headers={"User-Agent": CHROME_WIN})
    assert await auth_client.app.state.clicks.pending(await link_id(auth_client.app, code)) == 1
    assert await _flush(auth_client) == 1

    assert [r.device for r in await _rows(auth_client)] == ["bot", "desktop"]
    assert (await auth_client.get(f"/api/v1/links/{code}")).json()["clicks"] == 1
    stats = (await auth_client.get(f"/api/v1/links/{code}/stats")).json()
    assert stats["total"] == 1 and stats["bots"] == 1
    assert stats["devices"] == [{"name": "desktop", "count": 1}]


async def _insert(client, code: str, *rows: dict) -> None:
    async with client.app.state.db.sessionmaker() as s:
        link_id = (await s.scalars(select(Link.id).where(Link.code == code))).one()
        for r in rows:
            s.add(Click(link_id=link_id, **{"device": "desktop", "browser": "Chrome",
                                            "os": "Windows"} | r))
        await s.commit()


def _days_ago(n: int, hour: int = 0) -> datetime:
    today = datetime.now(UTC).date()
    return datetime.combine(today - timedelta(days=n), time(hour, 30), tzinfo=UTC)


async def test_stats_aggregation_and_zero_fill(auth_client):
    code = await _new_link(auth_client)
    other = await _new_link(auth_client)
    await _insert(
        auth_client, code,
        {"ts": _days_ago(0), "referrer_host": "t.co", "source": "qr"},
        {"ts": _days_ago(0), "referrer_host": "t.co", "device": "mobile", "browser": "Safari",
         "os": "iOS"},
        {"ts": _days_ago(0, 23), "device": "mobile", "browser": "Safari", "os": "iOS"},
        {"ts": _days_ago(2), "referrer_host": "news.ycombinator.com", "source": "qr"},
        {"ts": _days_ago(6), "browser": "Firefox", "os": "Linux", "source": "email"},
        {"ts": _days_ago(6), "device": "bot", "browser": "Other", "os": "Other"},
        {"ts": _days_ago(7)},  # outside the 7-day window
        {"ts": _days_ago(40)},  # outside the 30-day window
    )
    await _insert(auth_client, other, {"ts": _days_ago(0)})  # another link: never counted

    r = await auth_client.get(f"/api/v1/links/{code}/stats?days=7")
    assert r.status_code == 200, r.text
    s = r.json()
    assert (s["code"], s["days"], s["total"], s["bots"]) == (code, 7, 5, 1)
    today = datetime.now(UTC).date()
    assert [d["date"] for d in s["by_day"]] == [
        (today - timedelta(days=i)).isoformat() for i in range(6, -1, -1)
    ]
    assert [d["count"] for d in s["by_day"]] == [1, 0, 0, 0, 1, 0, 3]
    assert s["referrers"] == [
        {"name": "direct", "count": 2},
        {"name": "t.co", "count": 2},
        {"name": "news.ycombinator.com", "count": 1},
    ] or s["referrers"] == [
        {"name": "t.co", "count": 2},
        {"name": "direct", "count": 2},
        {"name": "news.ycombinator.com", "count": 1},
    ]
    assert s["devices"] == [{"name": "desktop", "count": 3}, {"name": "mobile", "count": 2}]
    assert s["browsers"] == [
        {"name": "Chrome", "count": 2}, {"name": "Safari", "count": 2},
        {"name": "Firefox", "count": 1},
    ]
    assert s["os"] == [
        {"name": "Windows", "count": 2}, {"name": "iOS", "count": 2},
        {"name": "Linux", "count": 1},
    ]
    assert s["sources"] == [{"name": "qr", "count": 2}, {"name": "email", "count": 1}]

    s30 = (await auth_client.get(f"/api/v1/links/{code}/stats?days=30")).json()
    assert len(s30["by_day"]) == 30 and s30["total"] == 6
    s90 = (await auth_client.get(f"/api/v1/links/{code}/stats?days=90")).json()
    assert len(s90["by_day"]) == 90 and s90["total"] == 7


async def test_stats_default_window_and_empty(auth_client):
    code = await _new_link(auth_client)
    s = (await auth_client.get(f"/api/v1/links/{code}/stats")).json()
    assert s["days"] == 7 and s["total"] == 0 and len(s["by_day"]) == 7
    assert all(d["count"] == 0 for d in s["by_day"])
    assert s["referrers"] == s["devices"] == s["sources"] == []


@pytest.mark.parametrize("days", ["14", "0", "abc", "-7"])
async def test_stats_invalid_days(auth_client, days):
    code = await _new_link(auth_client)
    r = await auth_client.get(f"/api/v1/links/{code}/stats?days={days}")
    assert r.status_code == 422


async def test_stats_owner_only(settings):
    async with make_client(settings) as c:
        await login_as(c, "owner@example.com")
        owner = dict(c.headers)
        code = await _new_link(c)
        c.headers.clear()
        assert (await c.get(f"/api/v1/links/{code}/stats")).status_code == 401
        await login_as(c, "intruder@example.com")
        r = await c.get(f"/api/v1/links/{code}/stats")
        assert r.status_code == 404 and r.json()["detail"] == "link not found"
        assert (await c.get("/api/v1/links/nope404/stats", headers=owner)).status_code == 404
        assert (await c.get(f"/api/v1/links/{code}/stats", headers=owner)).status_code == 200
