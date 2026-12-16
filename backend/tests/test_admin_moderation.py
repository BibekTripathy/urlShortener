"""M8 D: admin moderation API, the disabled-link behaviour and the owner email.

Admins here are made through ADMIN_EMAILS (the real sync path); 2FA is simulated by setting
`totp_enabled_at` directly, since the 2FA flow itself belongs to another feature.
"""

import json
import urllib.parse
from datetime import UTC, datetime

import pytest
from conftest import (
    RecordingSender,
    auth_headers,
    link_id,
    make_client,
    make_settings,
    register,
)
from fakeredis import FakeAsyncRedis
from sqlalchemy import select, update

from app import threats
from app.cache import link_key
from app.models import Domain, Link, Report, User

REPORTS = "/api/v1/reports"
ADMIN = "/api/v1/admin"
LINKS = "/api/v1/links"
ADMIN_EMAIL = "admin@example.com"
OWNER_EMAIL = "owner@example.com"


async def set_2fa(app, email: str, on: bool = True) -> None:
    async with app.state.db.sessionmaker() as s:
        await s.execute(update(User).where(User.email == email).values(
            totp_enabled_at=datetime.now(UTC) if on else None))
        await s.commit()


@pytest.fixture
async def world(tmp_path):
    """An app with an admin (2FA on), an owner with link `abc`, and a plain user."""
    settings = make_settings(tmp_path, admin_emails=ADMIN_EMAIL, require_verified_email=False)
    mail = RecordingSender()
    async with make_client(settings, email=mail) as c:
        c.mail = mail
        c.admin = auth_headers(await register(c, ADMIN_EMAIL))
        c.owner = auth_headers(await register(c, OWNER_EMAIL))
        c.plain = auth_headers(await register(c, "plain@example.com"))
        await set_2fa(c.app, ADMIN_EMAIL)
        r = await c.post(LINKS, json={"url": "https://example.com/x", "alias": "abc"},
                         headers=c.owner)
        assert r.status_code == 201, r.text
        yield c


async def report(c, code="abc", category="phishing", host="sho.rt", **extra):
    r = await c.post(REPORTS, json={"short_url": f"http://{host}/{code}",
                                    "category": category, **extra})
    assert r.status_code == 202


async def lid(c, code="abc") -> int:
    return await link_id(c.app, code)


async def link_row(app, code="abc") -> Link:
    async with app.state.db.sessionmaker() as s:
        return (await s.execute(select(Link).where(Link.code == code))).unique().scalar_one()


# --- the gate ------------------------------------------------------------------------------

async def test_unauthenticated_is_401_non_admin_403_admin_without_2fa_403(world):
    c = world
    url = f"{ADMIN}/reports"
    assert (await c.get(url)).status_code == 401
    r = await c.get(url, headers=c.plain)
    assert r.status_code == 403 and "two-factor" not in r.text
    r = await c.get(url, headers=c.owner)
    assert r.status_code == 403
    await set_2fa(c.app, ADMIN_EMAIL, on=False)
    r = await c.get(url, headers=c.admin)
    assert r.status_code == 403
    assert r.json()["detail"] == "admin access requires two-factor authentication"
    await set_2fa(c.app, ADMIN_EMAIL)
    assert (await c.get(url, headers=c.admin)).status_code == 200


async def test_every_admin_endpoint_is_gated(world):
    c = world
    calls = [
        ("get", f"{ADMIN}/reports", None),
        ("get", f"{ADMIN}/reports/sho.rt/abc", None),
        ("post", f"{ADMIN}/reports/dismiss", {"host": "sho.rt", "code": "abc"}),
        ("post", f"{ADMIN}/links/1/disable", {"reason": "x"}),
        ("post", f"{ADMIN}/links/1/enable", None),
    ]
    for method, url, payload in calls:
        r = await getattr(c, method)(url, headers=c.plain, **({"json": payload} if payload else {}))
        assert r.status_code == 403, (url, r.status_code)


async def test_an_api_key_style_bearer_token_gets_401(world):
    c = world
    r = await c.get(f"{ADMIN}/reports", headers={"Authorization": "Bearer shrt_whatever"})
    assert r.status_code == 401
    # Not even a valid session token is accepted as a Bearer credential.
    token = c.admin["Cookie"].split("=", 1)[1]
    r = await c.get(f"{ADMIN}/reports", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


async def test_posts_need_the_csrf_header(world):
    c = world
    no_csrf = auth_headers(c.admin["Cookie"].split("=", 1)[1], csrf=False)
    r = await c.post(f"{ADMIN}/links/{await lid(c)}/disable", json={"reason": "x"},
                     headers=no_csrf)
    assert r.status_code == 403
    assert (await link_row(c.app)).disabled_at is None


async def test_demoting_via_admin_emails_revokes_access(tmp_path):
    settings = make_settings(tmp_path, admin_emails=ADMIN_EMAIL, require_verified_email=False)
    async with make_client(settings) as c:
        h = auth_headers(await register(c, ADMIN_EMAIL))
        await set_2fa(c.app, ADMIN_EMAIL)
        assert (await c.get(f"{ADMIN}/reports", headers=h)).status_code == 200
        c.app.state.ctx.settings.admin_emails = ""  # the operator removed the address
        async with c.app.state.db.sessionmaker() as s:
            await s.execute(update(User).values(is_admin=False))  # what the next sync does
            await s.commit()
        assert (await c.get(f"{ADMIN}/reports", headers=h)).status_code == 403


# --- the queue -----------------------------------------------------------------------------

async def test_queue_groups_by_link_with_counts_categories_and_samples(world):
    c = world
    await c.post(LINKS, json={"url": "https://example.com/y", "alias": "def"}, headers=c.owner)
    await report(c, "abc", "phishing", details="fake login")
    # Different reporters: write rows directly (the endpoint dedupes one reporter per day).
    async with c.app.state.db.sessionmaker() as s:
        base = await s.scalar(select(Report))
        for i, cat in enumerate(("phishing", "spam")):
            s.add(Report(link_id=base.link_id, host="sho.rt", code="abc", category=cat,
                         details=f"d{i}", ip_hash=f"{i:064d}", report_day=base.report_day))
        await s.commit()
    await report(c, "def", "malware")
    await report(c, "ghost", "other")

    r = await c.get(f"{ADMIN}/reports", headers=c.admin)
    assert r.status_code == 200
    groups = {g["code"]: g for g in r.json()["groups"]}
    assert set(groups) == {"abc", "def", "ghost"}
    g = groups["abc"]
    assert g["count"] == 3 and g["categories"] == {"phishing": 2, "spam": 1}
    assert g["owner_email"] == OWNER_EMAIL and g["url_host"] == "example.com"
    assert g["short_url"] == "http://sho.rt/abc" and g["disabled"] is False
    assert 1 <= len(g["sample_details"]) <= 3 and "fake login" in g["sample_details"]
    assert g["link_id"] == await lid(c)
    assert groups["ghost"]["link_id"] is None and groups["ghost"]["owner_email"] is None
    # `url_host` is the destination host only, never the path.
    assert "/x" not in r.text.replace("sho.rt/abc", "")


async def test_queue_pages_with_a_cursor_and_filters_by_status(world):
    c = world
    for code in ("one", "two", "three"):
        await report(c, code)
    first = (await c.get(f"{ADMIN}/reports?limit=2", headers=c.admin)).json()
    assert len(first["groups"]) == 2 and first["next_cursor"]
    second = (await c.get(f"{ADMIN}/reports?limit=2&cursor={urllib.parse.quote(first['next_cursor'])}",
                          headers=c.admin)).json()
    assert len(second["groups"]) == 1 and second["next_cursor"] is None
    seen = [g["code"] for g in first["groups"] + second["groups"]]
    assert sorted(seen) == ["one", "three", "two"]
    r = await c.get(f"{ADMIN}/reports?status=dismissed", headers=c.admin)
    assert r.json()["groups"] == []
    assert (await c.get(f"{ADMIN}/reports?status=bogus", headers=c.admin)).status_code == 422


async def test_detail_lists_reports_and_the_link(world):
    c = world
    await report(c, details="fake", reporter_email="r@example.org")
    r = await c.get(f"{ADMIN}/reports/sho.rt/abc", headers=c.admin)
    body = r.json()
    assert r.status_code == 200 and len(body["reports"]) == 1
    assert body["reports"][0]["reporter_email"] == "r@example.org"
    assert body["link"]["url"] == "https://example.com/x" and body["link"]["disabled"] is False
    r = await c.get(f"{ADMIN}/reports/sho.rt/ghost", headers=c.admin)
    assert r.json() == {"reports": [], "link": None}


async def test_dismiss_closes_open_reports_of_the_group_only(world):
    c = world
    await report(c, "abc")
    await report(c, "other")
    r = await c.post(f"{ADMIN}/reports/dismiss", json={"host": "sho.rt", "code": "abc"},
                     headers=c.admin)
    assert r.status_code == 200 and r.json() == {"updated": 1}
    async with c.app.state.db.sessionmaker() as s:
        rows = {x.code: x for x in await s.scalars(select(Report))}
    assert rows["abc"].status == "dismissed" and rows["abc"].resolved_at is not None
    assert rows["abc"].resolved_by is not None and rows["other"].status == "open"
    listed = (await c.get(f"{ADMIN}/reports?status=dismissed", headers=c.admin)).json()
    assert [g["code"] for g in listed["groups"]] == ["abc"]
    assert (await c.get("/abc")).status_code == 302  # dismissing changes nothing about the link


# --- disable / enable ----------------------------------------------------------------------

async def test_disable_flips_a_live_redirect_to_the_403_page_at_once(world):
    c = world
    assert (await c.get("/abc")).status_code == 302  # primes the (memory) cache
    await report(c)
    r = await c.post(f"{ADMIN}/links/{await lid(c)}/disable", json={"reason": "phishing page"},
                     headers=c.admin)
    assert r.status_code == 200 and r.json()["link_id"] == await lid(c)
    page = await c.get("/abc")
    assert page.status_code == 403 and "location" not in page.headers
    assert "disabled by a moderator" in page.text
    assert "phishing page" not in page.text  # the reason is for owners and admins only
    row = await link_row(c.app)
    assert row.disabled_at is not None and row.disabled_reason == "phishing page"
    assert row.flagged_at is None  # the threat flag is a different thing
    async with c.app.state.db.sessionmaker() as s:
        assert (await s.scalar(select(Report))).status == "actioned"


async def test_disable_flips_a_redirect_with_the_redis_cache_too(tmp_path):
    redis = FakeAsyncRedis()
    settings = make_settings(tmp_path, admin_emails=ADMIN_EMAIL, require_verified_email=False)
    async with make_client(settings, redis=redis) as c:
        admin = auth_headers(await register(c, ADMIN_EMAIL))
        owner = auth_headers(await register(c, OWNER_EMAIL))
        await set_2fa(c.app, ADMIN_EMAIL)
        await c.post(LINKS, json={"url": "https://example.com/x", "alias": "abc"}, headers=owner)
        assert (await c.get("/abc")).status_code == 302
        key = "l2:" + link_key("sho.rt", "abc")
        assert json.loads(await redis.get(key))["f"] in (0, False)
        r = await c.post(f"{ADMIN}/links/{await lid(c)}/disable", json={"reason": "spam"},
                         headers=admin)
        assert r.status_code == 200
        assert json.loads(await redis.get(key))["f"] in (1, True)
        assert (await c.get("/abc")).status_code == 403
        # Re-enabling rewrites it back: redirects work again immediately.
        r = await c.post(f"{ADMIN}/links/{await lid(c)}/enable", headers=admin)
        assert r.status_code == 200
        assert (await c.get("/abc")).status_code == 302


async def test_disable_is_idempotent_and_keeps_the_first_timestamp_and_reason(world):
    c = world
    i = await lid(c)
    first = (await c.post(f"{ADMIN}/links/{i}/disable", json={"reason": "first"},
                          headers=c.admin)).json()
    second = (await c.post(f"{ADMIN}/links/{i}/disable", json={"reason": "second"},
                           headers=c.admin)).json()
    assert first["disabled_at"] == second["disabled_at"]
    assert (await link_row(c.app)).disabled_reason == "first"
    assert len([m for m in c.mail.sent if m.kind == "link_disabled"]) == 1  # one email only


async def test_disable_validates_the_reason_and_the_link(world):
    c = world
    i = await lid(c)
    for bad in ({}, {"reason": ""}, {"reason": "   "}, {"reason": "x" * 256}):
        r = await c.post(f"{ADMIN}/links/{i}/disable", json=bad, headers=c.admin)
        assert r.status_code == 422, bad
    r = await c.post(f"{ADMIN}/links/9999/disable", json={"reason": "x"}, headers=c.admin)
    assert r.status_code == 404
    assert (await c.post(f"{ADMIN}/links/9999/enable", headers=c.admin)).status_code == 404


async def test_enable_restores_the_redirect_and_clears_both_columns(world):
    c = world
    i = await lid(c)
    await c.post(f"{ADMIN}/links/{i}/disable", json={"reason": "oops"}, headers=c.admin)
    assert (await c.get("/abc")).status_code == 403
    r = await c.post(f"{ADMIN}/links/{i}/enable", headers=c.admin)
    assert r.status_code == 200
    row = await link_row(c.app)
    assert row.disabled_at is None and row.disabled_reason is None
    assert (await c.get("/abc")).status_code == 302


async def test_owners_cannot_re_enable_and_editing_the_url_keeps_it_disabled(world):
    c = world
    i = await lid(c)
    await c.post(f"{ADMIN}/links/{i}/disable", json={"reason": "abuse"}, headers=c.admin)
    assert (await c.post(f"{ADMIN}/links/{i}/enable", headers=c.owner)).status_code == 403
    r = await c.patch(f"{LINKS}/abc", json={"url": "https://example.org/new"}, headers=c.owner)
    assert r.status_code == 200
    assert r.json()["disabled"] is True and r.json()["disabled_reason"] == "abuse"
    assert (await c.get("/abc")).status_code == 403
    # ...and the owner sees it in their own list (the dashboard badge reads this).
    items = (await c.get(LINKS, headers=c.owner)).json()["items"]
    assert [x["disabled"] for x in items if x["code"] == "abc"] == [True]


async def test_a_disabled_password_link_is_still_403_and_cannot_be_unlocked(world):
    c = world
    await c.post(LINKS, json={"url": "https://example.com/p", "alias": "pwl", "password": "pw12pw12"},
                 headers=c.owner)
    assert (await c.get("/pwl")).status_code == 200  # the unlock form
    await c.post(f"{ADMIN}/links/{await lid(c, 'pwl')}/disable", json={"reason": "x"},
                 headers=c.admin)
    assert (await c.get("/pwl")).status_code == 403
    r = await c.post("/pwl", data={"password": "pw12pw12"})
    assert r.status_code == 403 and "location" not in r.headers


async def test_the_threat_rescan_neither_sets_nor_clears_disabled_at(tmp_path):
    settings = make_settings(tmp_path, admin_emails=ADMIN_EMAIL, require_verified_email=False)
    async with make_client(settings) as c:
        admin = auth_headers(await register(c, ADMIN_EMAIL))
        owner = auth_headers(await register(c, OWNER_EMAIL))
        await set_2fa(c.app, ADMIN_EMAIL)
        await c.post(LINKS, json={"url": "https://fine.example/", "alias": "ok1"}, headers=owner)
        await c.post(LINKS, json={"url": "https://fine.example/2", "alias": "ok2"}, headers=owner)
        await c.post(f"{ADMIN}/links/{await lid(c, 'ok1')}/disable", json={"reason": "r"},
                     headers=admin)
        before = (await link_row(c.app, "ok1")).disabled_at
        # A rescan over a clean feed: ok1 must stay disabled, ok2 must stay un-disabled.
        await threats.refresh_and_rescan(c.app.state.ctx)
        ok1, ok2 = await link_row(c.app, "ok1"), await link_row(c.app, "ok2")
        assert ok1.disabled_at == before and ok1.flagged_at is None
        assert ok2.disabled_at is None
        # Even when the disabled link's own target is on a feed, only flagged_at is touched.
        from datetime import UTC, datetime

        async with c.app.state.db.sessionmaker() as s:
            await s.execute(update(Link).where(Link.code == "ok1").values(
                flagged_at=datetime.now(UTC), flag_reason="URLhaus: x"))
            await s.commit()
        await threats.refresh_and_rescan(c.app.state.ctx)  # feed is clean: the rescan unflags...
        ok1 = await link_row(c.app, "ok1")
        assert ok1.flagged_at is None and ok1.disabled_at == before  # ...but not the disable
        assert (await c.get("/ok1")).status_code == 403


# --- pages ---------------------------------------------------------------------------------

async def test_the_403_page_links_to_the_report_page_on_base_url(world):
    c = world
    await c.post(f"{ADMIN}/links/{await lid(c)}/disable", json={"reason": "x"}, headers=c.admin)
    page = await c.get("/abc")
    expected = "http://sho.rt/app/report?url=" + urllib.parse.quote("http://sho.rt/abc", safe="")
    assert f'href="{expected}"' in page.text
    assert page.text.count("href=") == 1  # nothing points at the target
    assert "example.com" not in page.text


async def test_the_403_page_on_a_custom_host_still_links_to_the_primary_report_page(world):
    c = world
    async with c.app.state.db.sessionmaker() as s:
        d = Domain(hostname="go.example.com", owner_id=1, verified_at=datetime.now(UTC),
                   verification_token="t")
        s.add(d)
        await s.flush()
        s.add(Link(code="cust", url="https://example.com/c", domain_id=d.id, owner_id=2,
                   disabled_at=datetime.now(UTC), disabled_reason="r"))
        await s.commit()
    page = await c.get("/cust", headers={"Host": "go.example.com"})
    assert page.status_code == 403
    expected = "http://sho.rt/app/report?url=" + urllib.parse.quote(
        "https://go.example.com/cust", safe="")
    assert f'href="{expected}"' in page.text  # BASE_URL, not the visitor's host


async def test_the_unlock_page_has_the_report_link_and_stays_escaped(world):
    c = world
    await c.post(LINKS, json={"url": "https://example.com/p", "alias": "pwl", "password": "pw12pw12"},
                 headers=c.owner)
    for page in (await c.get("/pwl"), await c.post("/pwl", data={"password": "nope1234"})):
        assert 'href="http://sho.rt/app/report?url=http%3A%2F%2Fsho.rt%2Fpwl"' in page.text


async def test_a_threat_flagged_page_gets_the_report_link_too(world):
    c = world
    async with c.app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == "abc").values(
            flagged_at=datetime.now(UTC), flag_reason="URLhaus: malware_download"))
        await s.commit()
    await c.app.state.cache.delete(link_key("sho.rt", "abc"))
    page = await c.get("/abc")
    assert page.status_code == 403 and "reported as malicious by URLhaus" in page.text
    assert "app/report?url=" in page.text


# --- owner email ---------------------------------------------------------------------------

async def test_the_owner_is_emailed_with_an_escaped_reason(world):
    c = world
    reason = '<img src=x onerror=alert(1)> & "quotes"'
    await c.post(f"{ADMIN}/links/{await lid(c)}/disable", json={"reason": reason}, headers=c.admin)
    msg = c.mail.last("link_disabled")
    assert msg.to == OWNER_EMAIL and "http://sho.rt/abc" in msg.text
    assert reason in msg.text and "appeal" in msg.text
    assert "<img" not in msg.html and "&lt;img" in msg.html


async def test_a_failing_mail_sender_never_changes_the_response(tmp_path):
    class Broken:
        delivers = True

        async def send(self, msg):
            raise RuntimeError("smtp down: owner@example.com")

    settings = make_settings(tmp_path, admin_emails=ADMIN_EMAIL, require_verified_email=False)
    async with make_client(settings, email=Broken()) as c:
        admin = auth_headers(await register(c, ADMIN_EMAIL))
        owner = auth_headers(await register(c, OWNER_EMAIL))
        await set_2fa(c.app, ADMIN_EMAIL)
        await c.post(LINKS, json={"url": "https://example.com/x", "alias": "abc"}, headers=owner)
        r = await c.post(f"{ADMIN}/links/{await lid(c)}/disable", json={"reason": "r"},
                         headers=admin)
        assert r.status_code == 200
        assert (await c.get("/abc")).status_code == 403


async def test_links_without_an_owner_are_disabled_without_an_email(world):
    c = world
    async with c.app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == "abc").values(owner_id=None))
        await s.commit()
    r = await c.post(f"{ADMIN}/links/{await lid(c)}/disable", json={"reason": "r"},
                     headers=c.admin)
    assert r.status_code == 200
    assert not [m for m in c.mail.sent if m.kind == "link_disabled"]


# --- owner view ----------------------------------------------------------------------------

async def test_link_out_exposes_disabled_to_the_owner(world):
    c = world
    out = (await c.get(f"{LINKS}/abc", headers=c.owner)).json()
    assert (out["disabled"], out["disabled_reason"]) == (False, None)
    await c.post(f"{ADMIN}/links/{await lid(c)}/disable", json={"reason": "abuse"},
                 headers=c.admin)
    out = (await c.get(f"{LINKS}/abc", headers=c.owner)).json()
    assert (out["disabled"], out["disabled_reason"], out["flagged"]) == (True, "abuse", False)
