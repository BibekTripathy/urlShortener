"""M7 B: password-protected and max-click links.

GET form, POST unlock (body parsing, rate limit, Argon2), the atomic use reservation
(including under concurrency), preview bots, and how edits / the cache interact."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from conftest import link_id, login_as, make_client, make_settings
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app import protect
from app.cache import link_key
from app.models import Link

LINKS = "/api/v1/links"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
PW = "s3cret pass"
# Pinned literally (not imported from pages.py): changing it must be a deliberate edit here.
CSP = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
HUMAN = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
PREVIEW_BOTS = [
    "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)",
    "WhatsApp/2.23.20.0 A",
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
]


@pytest.fixture
async def pclient(tmp_path):
    """Logged-in client whose click flusher never runs mid-test, so the buffer can be
    asserted on (pending clicks / buffered events)."""
    async with make_client(make_settings(tmp_path, click_flush_seconds=3600)) as c:
        await login_as(c)
        yield c


async def create(c, alias: str, **extra) -> dict:
    r = await c.post(LINKS, json={"url": f"https://example.com/{alias}", "alias": alias, **extra})
    assert r.status_code == 201, r.text
    return r.json()


async def unlock(c, code: str, password: str, query: str = ""):
    # httpx sends `data=` as application/x-www-form-urlencoded, like a browser form.
    return await c.post(f"/{code}{query}", data={"password": password})


async def uses_of(app, code: str) -> int:
    async with app.state.db.sessionmaker() as s:
        return await s.scalar(select(Link.uses).where(Link.id == await link_id(app, code)))


async def pending(app, code: str) -> int:
    return await app.state.clicks.pending(await link_id(app, code))


async def set_columns(app, code: str, **values) -> None:
    """Change a link behind the API's back (as a rescan or another worker might) and drop
    its cache entry, unless the test wants the stale entry kept."""
    keep_cache = values.pop("keep_cache", False)
    async with app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == code).values(**values))
        await s.commit()
    if not keep_cache:
        await app.state.cache.delete(link_key("sho.rt", code))


def assert_locked_down(r) -> None:
    h = r.headers
    assert h["content-security-policy"] == CSP
    assert "form-action" not in h["content-security-policy"]  # would block the 303 in Chrome
    assert h["cache-control"] == "no-store"
    assert h["x-robots-tag"] == "noindex"
    assert h["referrer-policy"] == "no-referrer"
    assert h["content-type"].startswith("text/html")


# --- GET: the unlock form ----------------------------------------------------------------

async def test_get_shows_the_unlock_form_and_spends_nothing(pclient):
    await create(pclient, "pwl", password=PW, max_clicks=3)
    r = await pclient.get("/pwl")
    assert r.status_code == 200
    assert "location" not in r.headers
    assert_locked_down(r)
    body = r.text
    assert '<form method="post" action="/pwl"' in body
    assert '<label for="pw">Password</label>' in body
    assert 'name="password" type="password" autocomplete="current-password"' in body
    assert "example.com" not in body  # the target is exactly what the password protects
    assert await uses_of(pclient.app, "pwl") == 0
    assert await pending(pclient.app, "pwl") == 0


async def test_form_keeps_a_valid_src_and_drops_a_hostile_one(pclient):
    await create(pclient, "pws", password=PW)
    r = await pclient.get("/pws?src=Newsletter")
    assert 'action="/pws?src=Newsletter"' in r.text

    r = await pclient.get("/pws", params={"src": '"><script>alert(1)</script>'})
    assert r.status_code == 200
    assert "<script" not in r.text and "alert(1)" not in r.text
    assert 'action="/pws"' in r.text  # not a valid tag: not carried over at all


def test_unlock_page_escapes_everything_it_interpolates():
    r = protect.unlock_page(
        401, '"><script>x</script>', None, error='<img src=x onerror="alert(1)">'
    )
    body = r.body.decode()
    assert "<script>" not in body and "<img" not in body
    assert 'action="/&quot;&gt;&lt;script&gt;x&lt;/script&gt;"' in body
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in body
    assert_locked_down(r)


# --- POST: unlock -----------------------------------------------------------------------

async def test_wrong_password_is_401_with_the_form_again(pclient):
    await create(pclient, "pww", password=PW)
    r = await unlock(pclient, "pww", "not it")
    assert r.status_code == 401
    assert "location" not in r.headers
    assert_locked_down(r)
    assert '<form method="post" action="/pww"' in r.text
    assert 'role="alert"' in r.text and "Wrong password" in r.text
    assert 'aria-invalid="true"' in r.text
    assert await pending(pclient.app, "pww") == 0


async def test_right_password_is_303_no_store_and_records_the_click(pclient):
    await create(pclient, "pwr", password=PW)
    lid = await link_id(pclient.app, "pwr")
    r = await unlock(pclient, "pwr", PW, query="?src=QR")
    assert r.status_code == 303
    assert r.headers["location"] == "https://example.com/pwr"
    assert r.headers["cache-control"] == "no-store"
    assert await pclient.app.state.clicks.pending(lid) == 1
    batch = await pclient.app.state.clicks.drain()
    assert [(e.link_id, e.source) for e in batch.events] == [(lid, "qr")]  # ?src= survived
    # Nothing is remembered: the next visit asks again.
    assert (await pclient.get("/pwr")).status_code == 200


async def test_unicode_and_spaces_in_the_password(pclient):
    await create(pclient, "uni", password="pässwörd mit Leerzeichen ✓")
    r = await unlock(pclient, "uni", "pässwörd mit Leerzeichen ✓")
    assert r.status_code == 303
    assert (await unlock(pclient, "uni", "passwort mit leerzeichen")).status_code == 401


async def test_missing_password_is_400_and_not_charged(tmp_path):
    async with make_client(make_settings(tmp_path, login_rate_limit_per_minute=1)) as c:
        await login_as(c)
        await create(c, "pwe", password=PW)
        r = await c.post("/pwe", content=b"", headers=FORM)
        assert r.status_code == 400 and "Enter the password" in r.text
        assert_locked_down(r)
        assert (await unlock(c, "pwe", "")).status_code == 400
        assert (await c.post("/pwe", data={"other": "x"})).status_code == 400
        # A budget of 1, still unused: empty submissions never reached the limiter.
        assert (await unlock(c, "pwe", PW)).status_code == 303


async def test_unlock_answers_like_get_for_unknown_deleted_expired_flagged(pclient):
    assert (await unlock(pclient, "nosuch", PW)).status_code == 404

    await create(pclient, "gone", password=PW)
    assert (await pclient.delete(f"{LINKS}/gone")).status_code == 204
    assert (await unlock(pclient, "gone", PW)).status_code == 410

    await create(pclient, "old", password=PW, expires_in_days=1)
    await set_columns(pclient.app, "old", expires_at=datetime.now(UTC) - timedelta(minutes=1))
    assert (await unlock(pclient, "old", PW)).status_code == 410

    # Flags beat passwords: the right password still gets the "link disabled" page.
    await create(pclient, "flg", password=PW)
    await set_columns(pclient.app, "flg", flagged_at=datetime.now(UTC), flag_reason="test")
    r = await unlock(pclient, "flg", PW)
    assert r.status_code == 403 and "location" not in r.headers


async def test_post_on_a_link_without_password_is_405(pclient):
    await create(pclient, "plain")
    await create(pclient, "plainlim", max_clicks=1)
    for code in ("plain", "plainlim"):
        r = await unlock(pclient, code, PW)
        assert r.status_code == 405
        assert r.headers["allow"] == "GET"
    assert await uses_of(pclient.app, "plainlim") == 0  # POST is not a way to spend uses


async def test_unlock_is_rate_limited_per_ip_and_link(tmp_path):
    async with make_client(make_settings(tmp_path, login_rate_limit_per_minute=3)) as c:
        await login_as(c)
        await create(c, "rl1", password=PW)
        await create(c, "rl2", password=PW)
        for _ in range(3):
            assert (await unlock(c, "rl1", "guess")).status_code == 401
        # Every attempt is charged before verifying, so the 4th fails even when right.
        r = await unlock(c, "rl1", PW)
        assert r.status_code == 429
        assert r.headers["retry-after"] == "60"
        assert "Too many attempts" in r.text and "location" not in r.headers
        assert_locked_down(r)
        # Another link from the same IP has its own budget...
        assert (await unlock(c, "rl2", PW)).status_code == 303
        # ...and so does another IP on the same link.
        transport = ASGITransport(app=c.app, client=("203.0.113.9", 1234))
        async with AsyncClient(transport=transport, base_url="http://sho.rt") as other:
            assert (await unlock(other, "rl1", PW)).status_code == 303


async def test_body_over_4kb_is_413(pclient):
    await create(pclient, "big", password=PW)
    # Declared too big: refused from Content-Length alone.
    r = await pclient.post("/big", content=b"password=" + b"a" * 5000, headers=FORM)
    assert r.status_code == 413

    # No Content-Length (chunked): the stream is counted and reading stops at the cap,
    # long before the 50 KB the client would send.
    sent = []

    async def chunks():
        yield b"password="
        for _ in range(100):
            sent.append(1)
            yield b"a" * 512

    r = await pclient.post("/big", content=chunks(), headers=FORM)
    assert r.status_code == 413
    assert len(sent) < 20

    # Exactly at the cap is accepted (and just a wrong password).
    r = await pclient.post("/big", content=b"password=" + b"a" * (4096 - 9), headers=FORM)
    assert r.status_code == 401


async def test_other_content_types_are_415(pclient):
    await create(pclient, "ctype", password=PW)
    assert (await pclient.post("/ctype", json={"password": PW})).status_code == 415
    assert (await pclient.post("/ctype", files={"password": (None, PW)})).status_code == 415
    assert (await pclient.post("/ctype", content=f"password={PW}".encode())).status_code == 415
    # Parameters on the right type are fine (browsers may add a charset).
    r = await pclient.post(
        "/ctype", content=b"password=s3cret+pass",
        headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
    )
    assert r.status_code == 303


async def test_unlock_rechecks_the_database_not_just_the_cache(pclient):
    # Flagged behind a cached "protected" entry (e.g. by a rescan whose cache delete
    # another worker's in-process cache never saw): the right password must not reach the
    # target. The visitor is sent back through GET, which re-reads the database.
    await create(pclient, "stale", password=PW)
    assert (await pclient.get("/stale")).status_code == 200
    await set_columns(pclient.app, "stale", flagged_at=datetime.now(UTC), keep_cache=True)
    r = await unlock(pclient, "stale", PW)
    assert (r.status_code, r.headers["location"]) == (303, "/stale")
    assert (await pclient.get("/stale")).status_code == 403

    # Password removed behind the cache: nothing to check any more, GET redirects.
    await create(pclient, "stale2", password=PW)
    assert (await pclient.get("/stale2")).status_code == 200
    await set_columns(pclient.app, "stale2", password_hash=None, keep_cache=True)
    r = await unlock(pclient, "stale2", "anything", query="?src=mail")
    assert (r.status_code, r.headers["location"]) == (303, "/stale2?src=mail")
    r = await pclient.get(r.headers["location"])
    assert (r.status_code, r.headers["location"]) == (302, "https://example.com/stale2")


# --- max clicks ---------------------------------------------------------------------------

async def test_limited_link_counts_down_then_410(pclient):
    await create(pclient, "lim", max_clicks=2)
    for _ in range(2):
        r = await pclient.get("/lim")
        assert (r.status_code, r.headers["location"]) == (302, "https://example.com/lim")
        assert r.headers["cache-control"] == "no-store"
    r = await pclient.get("/lim")
    assert r.status_code == 410
    assert r.json()["detail"] == "this link has reached its click limit"
    assert await uses_of(pclient.app, "lim") == 2
    assert await pending(pclient.app, "lim") == 2  # a click per redirect, none for the 410
    info = (await pclient.get(f"{LINKS}/lim")).json()
    assert (info["max_clicks"], info["uses"]) == (2, 2)


@pytest.mark.parametrize("limit", [1, 5])
async def test_concurrent_visits_never_overshoot_the_limit(pclient, limit):
    await create(pclient, "rush", max_clicks=limit)
    rs = await asyncio.gather(*(pclient.get("/rush") for _ in range(20)))
    assert sorted(r.status_code for r in rs) == [302] * limit + [410] * (20 - limit)
    assert await uses_of(pclient.app, "rush") == limit
    assert await pending(pclient.app, "rush") == limit


async def test_concurrent_unlocks_spend_exactly_one_use(pclient):
    await create(pclient, "secret1", password=PW, max_clicks=1)
    rs = await asyncio.gather(*(unlock(pclient, "secret1", PW) for _ in range(20)))
    assert sorted(r.status_code for r in rs) == [303] + [410] * 19
    assert await uses_of(pclient.app, "secret1") == 1
    assert await pending(pclient.app, "secret1") == 1


@pytest.mark.parametrize("ua", PREVIEW_BOTS)
async def test_preview_bots_dont_spend_a_one_time_link(pclient, ua):
    await create(pclient, "otl", max_clicks=1)
    for _ in range(3):  # unfurled several times (several chats, retries)
        r = await pclient.get("/otl", headers={"User-Agent": ua})
        assert r.status_code == 200
        assert "location" not in r.headers
        assert "example.com" not in r.text  # the preview never reveals the target
        assert_locked_down(r)
    assert await uses_of(pclient.app, "otl") == 0
    assert (await pclient.app.state.clicks.drain()).events == []  # no click row either
    # The person who opens it still gets through, once.
    r = await pclient.get("/otl", headers={"User-Agent": HUMAN})
    assert (r.status_code, r.headers["location"]) == (302, "https://example.com/otl")
    assert (await pclient.get("/otl", headers={"User-Agent": HUMAN})).status_code == 410
    assert await uses_of(pclient.app, "otl") == 1


async def test_password_and_limit_spend_the_use_at_unlock(pclient):
    await create(pclient, "both", password=PW, max_clicks=1)
    for ua in (HUMAN, PREVIEW_BOTS[0]):  # bots get the form too; nobody spends on GET
        assert (await pclient.get("/both", headers={"User-Agent": ua})).status_code == 200
    assert (await unlock(pclient, "both", "wrong")).status_code == 401
    assert await uses_of(pclient.app, "both") == 0  # a wrong password spends nothing
    r = await unlock(pclient, "both", PW)
    assert (r.status_code, r.headers["location"]) == (303, "https://example.com/both")
    assert await uses_of(pclient.app, "both") == 1
    # Used up: the right password now gets 410; a wrong one still only learns "wrong".
    assert (await unlock(pclient, "both", PW)).status_code == 410
    assert (await unlock(pclient, "both", "wrong")).status_code == 401


async def test_lowering_max_clicks_below_uses_exhausts_and_uses_are_never_reset(pclient):
    await create(pclient, "low", max_clicks=5)
    for _ in range(3):
        assert (await pclient.get("/low")).status_code == 302
    r = await pclient.patch(f"{LINKS}/low", json={"max_clicks": 2})
    assert (r.json()["max_clicks"], r.json()["uses"]) == (2, 3)
    assert (await pclient.get("/low")).status_code == 410
    # Raising it again gives exactly the difference.
    await pclient.patch(f"{LINKS}/low", json={"max_clicks": 4})
    assert (await pclient.get("/low")).status_code == 302
    assert (await pclient.get("/low")).status_code == 410
    # Removing the limit makes it a plain link; the spent count is kept, not reset.
    r = await pclient.patch(f"{LINKS}/low", json={"max_clicks": None})
    assert (r.json()["max_clicks"], r.json()["uses"]) == (None, 4)
    assert (await pclient.get("/low")).status_code == 302
    assert await uses_of(pclient.app, "low") == 4


# --- edits and the cache ------------------------------------------------------------------

async def test_removing_the_password_makes_the_next_get_a_plain_redirect(pclient):
    await create(pclient, "unpw", password=PW)
    assert (await pclient.get("/unpw")).status_code == 200
    r = await pclient.patch(f"{LINKS}/unpw", json={"password": None})
    assert r.status_code == 200 and r.json()["has_password"] is False
    r = await pclient.get("/unpw")
    assert (r.status_code, r.headers["location"]) == (302, "https://example.com/unpw")
    assert (await pclient.app.state.cache.get(link_key("sho.rt", "unpw"))).plain


async def test_changing_the_password_takes_effect_immediately(pclient):
    await create(pclient, "chpw", password=PW)
    await pclient.patch(f"{LINKS}/chpw", json={"password": "brand new"})
    assert (await unlock(pclient, "chpw", PW)).status_code == 401
    assert (await unlock(pclient, "chpw", "brand new")).status_code == 303


async def test_setting_a_password_needs_the_csrf_header(pclient):
    await create(pclient, "csrfpw")
    csrf = pclient.headers.pop("X-Requested-With")
    r = await pclient.patch(f"{LINKS}/csrfpw", json={"password": "sneaky one"})
    assert r.status_code == 403
    pclient.headers["X-Requested-With"] = csrf
    assert (await pclient.get("/csrfpw")).status_code == 302  # still not protected


async def test_cache_entry_stays_limited_after_exhaustion(pclient):
    await create(pclient, "lcache", max_clicks=1)
    cache, key = pclient.app.state.cache, link_key("sho.rt", "lcache")
    assert (await cache.get(key)).limited
    assert (await pclient.get("/lcache")).status_code == 302
    assert (await pclient.get("/lcache")).status_code == 410
    # Exhaustion is never cached as anything else (certainly not as a plain link, which
    # the Go redirector would then serve from the cache alone).
    entry = await cache.get(key)
    assert entry.limited and not entry.plain and entry.url == "https://example.com/lcache"
    # Reloaded from the database: still limited, still 410.
    await cache.delete(key)
    assert (await pclient.get("/lcache")).status_code == 410
    assert (await cache.get(key)).limited
