"""M8 D: the public abuse-report endpoint (`POST /api/v1/reports`).

The contract under test: every well-formed request gets the same 202 (so the endpoint is not
an oracle for which codes exist), bad input is dropped silently, nothing identifies the
reporter, and a reporter's repeats are deduplicated per day by the database itself.
"""

import asyncio
from datetime import UTC, datetime

from conftest import make_client, make_settings
from sqlalchemy import func, select

from app import crypto, moderation, protect
from app.models import Domain, Link, Report
from app.schemas import ReportIn

REPORTS = "/api/v1/reports"
LINKS = "/api/v1/links"


def body(short_url="http://sho.rt/abc", category="phishing", **extra) -> dict:
    return {"short_url": short_url, "category": category, **extra}


async def make_link(c, code="abc") -> dict:
    r = await c.post(LINKS, json={"url": f"https://example.com/{code}", "alias": code})
    assert r.status_code == 201, r.text
    return r.json()


async def rows(app) -> list[Report]:
    async with app.state.db.sessionmaker() as s:
        return list(await s.scalars(select(Report).order_by(Report.id)))


# --- always 202, identical bodies ----------------------------------------------------------

async def test_every_well_formed_request_gets_the_same_202(auth_client):
    c = auth_client
    await make_link(c, "abc")
    cases = [
        body("http://sho.rt/abc"),  # exists
        body("http://sho.rt/nothere"),  # unknown code
        body("not a url at all"),  # malformed
        body("ftp://sho.rt/abc"),  # wrong scheme
        body("http://sho.rt/a/b"),  # not a single segment
        body("http://evil.example/abc"),  # not our host
        body("http://sho.rt/abc", website="http://spam.example"),  # honeypot
        body("http://sho.rt/", details="x" * 1000),  # no code
    ]
    seen = set()
    for case in cases:
        r = await c.post(REPORTS, json=case)
        assert r.status_code == 202, (case, r.text)
        seen.add(r.text)
    assert seen == {"{}"}


async def test_public_endpoint_needs_no_session_and_no_csrf_header(client):
    r = await client.post(REPORTS, json=body())
    assert r.status_code == 202


async def test_schema_errors_are_422_and_nothing_else_is(client):
    assert (await client.post(REPORTS, json=body(category="rude"))).status_code == 422
    assert (await client.post(REPORTS, json=body(details="x" * 1001))).status_code == 422
    assert (await client.post(REPORTS, json=body(reporter_email="nope"))).status_code == 422
    assert (await client.post(REPORTS, json={"category": "spam"})).status_code == 422
    # A blank optional email is simply "no email" (the form sends "" for an empty input).
    assert (await client.post(REPORTS, json=body(reporter_email=""))).status_code == 202


# --- what gets stored ----------------------------------------------------------------------

async def test_report_for_a_live_link_is_stored_and_linked(auth_client):
    c = auth_client
    await make_link(c, "abc")
    r = await c.post(REPORTS, json=body(details="steals logins", reporter_email="r@example.org"))
    assert r.status_code == 202
    [row] = await rows(c.app)
    assert (row.host, row.code, row.category, row.status) == ("sho.rt", "abc", "phishing", "open")
    assert row.details == "steals logins" and row.reporter_email == "r@example.org"
    assert row.link_id is not None and row.resolved_at is None


async def test_unknown_codes_are_kept_without_a_link(client):
    await client.post(REPORTS, json=body("http://sho.rt/ghost"))
    [row] = await rows(client.app)
    assert (row.code, row.link_id) == ("ghost", None)


async def test_foreign_hosts_malformed_urls_and_honeypot_store_nothing(auth_client):
    c = auth_client
    await make_link(c, "abc")
    for case in (
        body("http://evil.example/abc"), body("javascript:alert(1)"), body("http://sho.rt/a/b"),
        body("http://sho.rt/" + "x" * 33), body("http://sho.rt/abc", website="bot"),
        body("//sho.rt/abc"),
    ):
        assert (await c.post(REPORTS, json=case)).status_code == 202
    assert await rows(c.app) == []


async def test_host_is_case_and_alias_insensitive_and_stored_canonically(auth_client):
    c = auth_client
    await make_link(c, "abc")
    await c.post(REPORTS, json=body("HTTP://SHO.RT/abc"))
    [row] = await rows(c.app)
    assert row.host == "sho.rt" and row.link_id is not None


async def test_reports_on_a_verified_custom_domain_are_linked(auth_client):
    c = auth_client
    async with c.app.state.db.sessionmaker() as s:
        d = Domain(hostname="go.example.com", owner_id=1, verified_at=datetime.now(UTC),
                   verification_token="t")
        s.add(d)
        await s.flush()
        s.add(Link(code="cust", url="https://example.com/x", domain_id=d.id, owner_id=1))
        await s.commit()
    await c.post(REPORTS, json=body("https://go.example.com/cust"))
    await c.post(REPORTS, json=body("https://unverified.example.com/cust"))
    [row] = await rows(c.app)
    assert (row.host, row.code) == ("go.example.com", "cust") and row.link_id is not None


# --- privacy -------------------------------------------------------------------------------

async def test_no_raw_ip_is_stored_only_a_keyed_hash_of_the_bucket(auth_client):
    c = auth_client
    await make_link(c, "abc")
    await c.post(REPORTS, json=body(reporter_email="r@example.org"))
    [row] = await rows(c.app)
    secret = c.app.state.ctx.settings.secret_key
    assert row.ip_hash == crypto.hmac_hex(secret, "report-ip-v1", protect.ip_bucket("127.0.0.1"))
    assert len(row.ip_hash) == 64
    # Scan every column of the row, and a full dump of the table, for the address.
    dump = repr({k: v for k, v in vars(row).items() if not k.startswith("_")})
    assert "127.0.0.1" not in dump
    async with c.app.state.db.sessionmaker() as s:
        everything = str((await s.execute(select(Report))).all())
        assert "127.0.0.1" not in everything


async def test_ip_hash_is_per_bucket_so_an_ipv6_64_is_one_reporter(auth_client):
    c = auth_client
    ctx = c.app.state.ctx
    link = ReportIn(short_url="http://sho.rt/abc", category="spam")
    async with ctx.db.sessionmaker() as s:
        for ip in ("2001:db8:1:2::1", "2001:db8:1:2:ffff::9", "2001:db8:1:3::1"):
            await moderation.submit_report(ctx, s, link, protect.ip_bucket(ip))
    got = await rows(c.app)
    # First two addresses share a /64: one row (deduped). The third is another network.
    assert len(got) == 2 and got[0].ip_hash != got[1].ip_hash
    assert got[0].ip_hash == crypto.hmac_hex(
        ctx.settings.secret_key, "report-ip-v1", protect.ip_bucket("2001:db8:1:2::5")
    )


# --- dedupe --------------------------------------------------------------------------------

async def test_a_repeat_report_the_same_day_is_deduplicated_but_still_202(auth_client):
    c = auth_client
    await make_link(c, "abc")
    await make_link(c, "def")
    for _ in range(3):
        assert (await c.post(REPORTS, json=body("http://sho.rt/abc"))).status_code == 202
    assert (await c.post(REPORTS, json=body("http://sho.rt/def"))).status_code == 202
    assert sorted(r.code for r in await rows(c.app)) == ["abc", "def"]


async def test_concurrent_duplicate_reports_store_one_row_and_both_get_202(auth_client):
    c = auth_client
    await make_link(c, "abc")
    results = await asyncio.gather(
        *(c.post(REPORTS, json=body("http://sho.rt/abc")) for _ in range(5))
    )
    assert [r.status_code for r in results] == [202] * 5
    assert len(await rows(c.app)) == 1


async def test_yesterdays_report_does_not_block_todays(auth_client):
    c = auth_client
    await make_link(c, "abc")
    await c.post(REPORTS, json=body())
    async with c.app.state.db.sessionmaker() as s:
        row = await s.scalar(select(Report))
        row.report_day = datetime(2020, 1, 1, tzinfo=UTC).date()
        await s.commit()
    await c.post(REPORTS, json=body())
    assert await _count(c.app) == 2


async def _count(app) -> int:
    async with app.state.db.sessionmaker() as s:
        return await s.scalar(select(func.count(Report.id)))


# --- rate limit ----------------------------------------------------------------------------

async def test_the_limiter_returns_429_and_charges_every_call(tmp_path):
    settings = make_settings(tmp_path, report_rate_limit_per_hour=3)
    async with make_client(settings) as c:
        # Dropped input is charged too: the limiter is in front of everything.
        statuses = [(await c.post(REPORTS, json=body("garbage"))).status_code for _ in range(5)]
    assert statuses == [202, 202, 202, 429, 429]


async def test_report_does_not_touch_the_link_or_its_cache(auth_client):
    c = auth_client
    await make_link(c, "abc")
    for _ in range(3):
        await c.post(REPORTS, json=body())
    assert (await c.get("/abc")).status_code == 302  # a report is a signal, never an action
