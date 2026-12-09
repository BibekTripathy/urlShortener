"""M7 A, malicious-URL scanning through the app: create / edit / bulk checks, fail-open,
the URLhaus refresh, rescans (flag, unflag, cache invalidation), the cron endpoint, the
Redis-locked background loop and the "link disabled" page.

Every outbound request goes to `FakeSources`, an httpx.MockTransport standing in for
URLhaus and Google Safe Browsing (nothing here can reach the network)."""

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from conftest import login_as, make_client, make_settings
from fakeredis import FakeAsyncRedis
from sqlalchemy import select, update

from app import threats
from app.cache import link_key
from app.models import Link, ThreatUrl
from app.threat_feeds import _status_hint, normalize_url, url_hash

LINKS = "/api/v1/links"
BULK = "/api/v1/links/bulk"
REFRESH = "/api/v1/internal/threats/refresh"
URLHAUS_HOST = "urlhaus-api.abuse.ch"
SB_HOST = "safebrowsing.googleapis.com"
# Distinctive values, so a leak into a log line or a response body is easy to spot.
KEY = "urlhaus-SECRET-key-4f2a"
SB_KEY = "gsb-SECRET-key-9c1e"
CRON = "cron-SECRET-7d3b"
BEARER = {"Authorization": f"Bearer {CRON}"}


class FakeSources:
    """URLhaus + Safe Browsing behind one MockTransport. Tests change the attributes
    between calls (the feed text, Safe Browsing matches or a failure mode)."""

    def __init__(self, feed: str = "") -> None:
        self.feed = feed
        self.feed_status = 200
        self.sb_matches: dict[str, str] = {}  # normalized URL -> threatType
        self.sb_failure: str | None = None  # "500" | "timeout" | "json"
        self.requests: list[httpx.Request] = []
        self.feed_requested = asyncio.Event()

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == URLHAUS_HOST:
            self.feed_requested.set()
            return httpx.Response(self.feed_status, text=self.feed)
        if request.url.host == SB_HOST:
            if self.sb_failure == "500":
                return httpx.Response(500, json={"error": {"code": 500}})
            if self.sb_failure == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            if self.sb_failure == "json":
                return httpx.Response(200, text="<html>Service Unavailable</html>")
            sent = [e["url"] for e in json.loads(request.content)["threatInfo"]["threatEntries"]]
            matches = [{"threatType": self.sb_matches[u], "platformType": "ANY_PLATFORM",
                        "threatEntryType": "URL", "threat": {"url": u}, "cacheDuration": "300s"}
                       for u in sent if u in self.sb_matches]
            return httpx.Response(200, json={"matches": matches} if matches else {})
        raise AssertionError(f"unexpected outbound request to {request.url.host}")

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def to(self, host: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == host]

    def sb_entries(self) -> list[list[str]]:
        """The URLs sent in each Safe Browsing request."""
        return [[e["url"] for e in json.loads(r.content)["threatInfo"]["threatEntries"]]
                for r in self.to(SB_HOST)]


@pytest.fixture
def sources() -> FakeSources:
    return FakeSources()


@asynccontextmanager
async def scan_client(tmp_path, sources: FakeSources, redis=None, **overrides):
    """A logged-in client with every threat integration switched on (mocked)."""
    values = {"urlhaus_auth_key": KEY, "safe_browsing_api_key": SB_KEY, "cron_secret": CRON}
    values.update(overrides)
    settings = make_settings(tmp_path, **values)
    async with make_client(settings, redis=redis, http=sources.client()) as c:
        await login_as(c)
        yield c


@pytest.fixture
async def tc(tmp_path, sources):
    async with scan_client(tmp_path, sources) as c:
        yield c


async def seed_urlhaus(app, *urls: str, source: str = "urlhaus") -> None:
    async with app.state.db.sessionmaker() as s:
        for u in urls:
            s.add(ThreatUrl(url_hash=url_hash(normalize_url(u)), source=source,
                            threat="malware_download", fetched_at=datetime.now(UTC)))
        await s.commit()


async def stored_hashes(app, source: str = "urlhaus") -> set[str]:
    async with app.state.db.sessionmaker() as s:
        return set(await s.scalars(select(ThreatUrl.url_hash).where(ThreatUrl.source == source)))


async def link_row(app, code: str) -> Link:
    async with app.state.db.sessionmaker() as s:
        return await s.scalar(select(Link).where(Link.code == code))


async def create(c, url: str, alias: str, status: int = 201) -> dict:
    r = await c.post(LINKS, json={"url": url, "alias": alias})
    assert r.status_code == status, r.text
    return r.json()


async def cron(c) -> dict:
    r = await c.get(REFRESH, headers=BEARER)
    assert r.status_code == 200, r.text
    return r.json()


# --- create / edit / bulk ------------------------------------------------------------------

async def test_create_rejects_urlhaus_url_in_any_spelling(tc):
    await seed_urlhaus(tc.app, "http://evil.example/payload.exe")
    for spelling in ("http://evil.example/payload.exe",
                     "HTTP://EVIL.example:80/payload.exe#x",
                     "http://someone@evil.example./payload.exe"):
        r = await tc.post(LINKS, json={"url": spelling})
        assert r.status_code == 422, spelling
        assert r.json()["detail"] == (
            "url is flagged as malicious by URLhaus (malware_download)")
    # a different path on the same host is a different URL
    await create(tc, "http://evil.example/other", "other1")


async def test_create_rejects_safe_browsing_match(tc, sources):
    sources.sb_matches = {"https://phish.example/login": "SOCIAL_ENGINEERING"}
    r = await tc.post(LINKS, json={"url": "https://phish.example/login#tracking"})
    assert r.status_code == 422
    assert r.json()["detail"] == (
        "url is flagged as malicious by Google Safe Browsing (SOCIAL_ENGINEERING)")
    # The normalized URL was sent: no fragment, no credentials leave the server.
    assert sources.sb_entries()[-1] == ["https://phish.example/login"]
    await create(tc, "https://clean.example/", "clean1")


async def test_urlhaus_hit_is_not_sent_to_safe_browsing(tc, sources):
    await seed_urlhaus(tc.app, "http://evil.example/x")
    await create(tc, "http://evil.example/x", "evil1", status=422)
    assert sources.to(SB_HOST) == []


async def test_patch_url_to_flagged_target_is_rejected(tc):
    await create(tc, "https://example.com/", "edit1")
    await seed_urlhaus(tc.app, "http://evil.example/x")
    r = await tc.patch(f"{LINKS}/edit1", json={"url": "http://evil.example/x"})
    assert r.status_code == 422 and "URLhaus" in r.json()["detail"]
    assert (await link_row(tc.app, "edit1")).url == "https://example.com/"
    r = await tc.patch(f"{LINKS}/edit1", json={"url": "https://example.org/"})
    assert r.status_code == 200


async def test_bulk_scans_once_and_rejects_only_flagged_items(tc, sources):
    await seed_urlhaus(tc.app, "http://evil.example/x")
    sources.sb_matches = {"https://phish.example/": "SOCIAL_ENGINEERING"}
    items = [
        {"url": "https://ok.example/1"},
        {"url": "http://evil.example/x"},
        {"url": "https://phish.example/"},
        {"url": "https://ok.example/2"},
        {"url": "not a url"},
    ]
    r = await tc.post(BULK, json={"items": items})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] == 2 and body["failed"] == 3
    results = body["results"]
    assert [x["ok"] for x in results] == [True, False, False, True, False]
    assert results[1]["error"] == {
        "status": 422, "detail": "url is flagged as malicious by URLhaus (malware_download)"}
    assert results[2]["error"]["detail"] == (
        "url is flagged as malicious by Google Safe Browsing (SOCIAL_ENGINEERING)")
    # ONE Safe Browsing request for the whole batch (the URLhaus hit and the invalid item
    # not included), not one per item.
    assert sources.sb_entries() == [
        ["https://ok.example/1", "https://phish.example/", "https://ok.example/2"]]


async def test_bulk_calls_scan_urls_once(tc, monkeypatch):
    calls: list[list[str]] = []
    real = threats.scan_urls

    async def spy(ctx, urls):
        calls.append(list(urls))
        return await real(ctx, urls)

    monkeypatch.setattr(threats, "scan_urls", spy)
    items = [{"url": f"https://ok.example/{i}"} for i in range(5)]
    assert (await tc.post(BULK, json={"items": items})).json()["created"] == 5
    assert calls == [[f"https://ok.example/{i}" for i in range(5)]]


# --- fail open -----------------------------------------------------------------------------

@pytest.mark.parametrize("failure", ["500", "timeout", "json"])
async def test_safe_browsing_failure_fails_open(tc, sources, failure, caplog):
    caplog.set_level(logging.DEBUG)
    sources.sb_failure = failure
    sources.sb_matches = {"https://phish.example/": "MALWARE"}  # unreachable while failing
    await create(tc, "https://phish.example/", f"open{failure}")
    r = await tc.post(BULK, json={"items": [{"url": "https://phish.example/b"}]})
    assert r.json()["created"] == 1
    assert "Google Safe Browsing failed" in caplog.text
    assert SB_KEY not in caplog.text


async def test_urlhaus_lookup_failure_fails_open(tc, monkeypatch, caplog):
    async def broken(ctx, normalized):
        raise RuntimeError("database is on fire: SELECT ... https://user-url.example/")

    monkeypatch.setattr(threats, "_urlhaus_lookup", broken)
    await create(tc, "https://anything.example/", "dbdown")
    assert "URLhaus lookup failed (RuntimeError)" in caplog.text
    assert "user-url.example" not in caplog.text  # only the exception type is logged


async def test_scan_urls_skips_bad_inputs_and_keys_by_input(tc, sources):
    ctx = tc.app.state.ctx
    sources.sb_matches = {"http://evil.example/": "MALWARE"}
    inputs = ["HTTP://Evil.Example", "http://evil.example/#frag", "ftp://evil.example/",
              "not a url", "", "http://evil.example/", "https://clean.example/"]
    verdicts = await threats.scan_urls(ctx, inputs)
    flagged = threats.Verdict("Google Safe Browsing", "MALWARE")
    assert verdicts == {"HTTP://Evil.Example": flagged, "http://evil.example/#frag": flagged,
                        "http://evil.example/": flagged}
    # three spellings of one URL -> one entry; non-http inputs never sent
    assert sources.sb_entries() == [["http://evil.example/", "https://clean.example/"]]
    assert await threats.scan_urls(ctx, []) == {}


async def test_safe_browsing_batches_of_500(tc, sources):
    urls = [f"https://site{i}.example/page" for i in range(1201)]
    sources.sb_matches = {urls[0]: "MALWARE", urls[700]: "SOCIAL_ENGINEERING",
                          urls[1200]: "UNWANTED_SOFTWARE"}
    verdicts = await threats.scan_urls(tc.app.state.ctx, urls)
    assert [len(batch) for batch in sources.sb_entries()] == [500, 500, 201]
    assert {u: v.threat for u, v in verdicts.items()} == {
        urls[0]: "MALWARE", urls[700]: "SOCIAL_ENGINEERING", urls[1200]: "UNWANTED_SOFTWARE"}


async def test_without_keys_nothing_is_sent(tmp_path, sources):
    async with scan_client(tmp_path, sources, safe_browsing_api_key=None,
                           urlhaus_auth_key=None) as c:
        await create(c, "https://example.com/", "nokeys")
    assert sources.requests == []


# --- URLhaus refresh -----------------------------------------------------------------------

async def test_refresh_stores_deduplicated_hashes(tc, sources):
    sources.feed = ("# URLhaus\r\nhttp://evil.example/a\r\nHTTP://EVIL.example:80/a\r\n"
                    "junk line\r\nhttps://phish.example/b?x=1\r\n")
    assert await threats.refresh_urlhaus(tc.app.state.ctx) == 2
    assert await stored_hashes(tc.app) == {
        url_hash("http://evil.example/a"), url_hash("https://phish.example/b?x=1")}
    (req,) = sources.to(URLHAUS_HOST)
    assert req.url.path == f"/v2/files/exports/{KEY}/urls_recent.txt"
    assert req.headers["Auth-Key"] == KEY


async def test_refresh_replaces_rows_and_keeps_other_sources(tc, sources):
    await seed_urlhaus(tc.app, "http://old.example/")
    await seed_urlhaus(tc.app, "http://manual.example/", source="manual")
    sources.feed = "http://new.example/\n"
    assert await threats.refresh_urlhaus(tc.app.state.ctx) == 1
    assert await stored_hashes(tc.app) == {url_hash("http://new.example/")}
    assert await stored_hashes(tc.app, "manual") == {url_hash("http://manual.example/")}


@pytest.mark.parametrize("status", [401, 403, 410, 500])
async def test_failed_download_keeps_previous_rows_and_hides_key(tc, sources, status, caplog):
    caplog.set_level(logging.DEBUG)
    sources.feed = "http://evil.example/a\n"
    await cron(tc)
    before = await stored_hashes(tc.app)
    assert len(before) == 1

    sources.feed_status = status
    r = await tc.get(REFRESH, headers=BEARER)
    summary = r.json()
    assert summary["feed_rows"] is None
    assert summary["errors"] == [f"URLhaus feed: HTTP {status}"
                                 + _status_hint(status)]
    assert await stored_hashes(tc.app) == before  # the old list still protects
    assert f"HTTP {status}" in caplog.text
    # The key is in the export URL's path: it must never reach a log line or a response.
    assert KEY not in caplog.text and KEY not in r.text
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


async def test_empty_feed_keeps_previous_rows(tc, sources):
    await seed_urlhaus(tc.app, "http://evil.example/a")
    sources.feed = "# nothing but comments\n"
    summary = await cron(tc)
    assert "no URLs" in summary["errors"][0]
    assert await stored_hashes(tc.app) == {url_hash("http://evil.example/a")}


async def test_refresh_is_one_transaction(tc, sources):
    # The new list collides (UNIQUE url_hash) with a row of another source, so the INSERT
    # fails after the DELETE already ran: the rollback must bring the old rows back.
    await seed_urlhaus(tc.app, "http://old.example/")
    await seed_urlhaus(tc.app, "http://clash.example/", source="manual")
    sources.feed = "http://fresh.example/\nhttp://clash.example/\n"
    summary = await cron(tc)
    assert summary["feed_rows"] is None
    assert summary["errors"] == ["URLhaus feed: storing the feed failed (IntegrityError)"]
    assert await stored_hashes(tc.app) == {url_hash("http://old.example/")}


async def test_no_key_skips_refresh_and_warns_once(tmp_path, sources, monkeypatch, caplog):
    monkeypatch.setattr(threats, "_warned_no_key", False)
    async with scan_client(tmp_path, sources, urlhaus_auth_key=None) as c:
        for _ in range(2):
            summary = await cron(c)
            assert summary["feed_rows"] is None and summary["errors"] == []
    assert caplog.text.count("URLHAUS_AUTH_KEY is not set") == 1
    assert sources.to(URLHAUS_HOST) == []


# --- rescan --------------------------------------------------------------------------------

async def test_rescan_flags_and_unflags_and_invalidates_cache(tc, sources):
    await create(tc, "http://evil.example/a", "victim")
    await create(tc, "https://fine.example/", "bystander")
    key = link_key("sho.rt", "victim")
    assert (await tc.get("/victim")).status_code == 302
    assert await tc.app.state.cache.get(key) is not None  # primed

    sources.feed = "http://evil.example/a\n"
    summary = await cron(tc)
    assert summary == {"feed_rows": 1, "scanned": 2, "flagged": 1, "unflagged": 0,
                       "errors": [], "partial": False}
    # rewritten after the commit with the flagged state (not just dropped: see cache.py)
    assert (await tc.app.state.cache.get(key)).flagged is True
    row = await link_row(tc.app, "victim")
    assert row.flagged_at is not None and row.flag_reason == "URLhaus: malware_download"
    assert (await tc.get("/victim")).status_code == 403
    info = (await tc.get(f"{LINKS}/victim")).json()
    assert (info["flagged"], info["flag_reason"]) == (True, "URLhaus: malware_download")
    assert (await tc.get("/bystander")).status_code == 302

    summary = await cron(tc)  # unchanged feed: nothing to do
    assert (summary["flagged"], summary["unflagged"]) == (0, 0)

    sources.feed = "http://other.example/\n"  # the URL left the feed
    assert (await tc.get("/victim")).status_code == 403  # re-cache the flagged entry
    summary = await cron(tc)
    assert (summary["flagged"], summary["unflagged"]) == (0, 1)
    assert (await tc.app.state.cache.get(key)).flagged is False
    row = await link_row(tc.app, "victim")
    assert (row.flagged_at, row.flag_reason) == (None, None)
    assert (await tc.get("/victim")).status_code == 302


async def test_failed_source_never_unflags_its_own_flags(tc, sources):
    await create(tc, "https://phish.example/login", "phish")
    await create(tc, "http://malware.example/x", "malware")
    sources.sb_matches = {"https://phish.example/login": "SOCIAL_ENGINEERING"}
    sources.feed = "http://malware.example/x\n"
    assert (await cron(tc))["flagged"] == 2
    assert (await link_row(tc.app, "phish")).flag_reason == (
        "Google Safe Browsing: SOCIAL_ENGINEERING")

    # Safe Browsing is down and URLhaus dropped the malware URL: only URLhaus may unflag.
    sources.sb_failure, sources.sb_matches = "500", {}
    sources.feed = "http://unrelated.example/\n"
    summary = await cron(tc)
    assert summary["unflagged"] == 1
    assert summary["errors"] == ["Google Safe Browsing lookup failed"]
    assert (await link_row(tc.app, "phish")).flagged_at is not None  # kept
    assert (await link_row(tc.app, "malware")).flagged_at is None

    # Now the other way round: the URLhaus download fails, so URLhaus can't unflag.
    sources.sb_failure = None
    sources.sb_matches = {"https://phish.example/login": "SOCIAL_ENGINEERING"}
    sources.feed = "http://malware.example/x\n"
    await cron(tc)
    assert (await link_row(tc.app, "malware")).flagged_at is not None
    assert (await link_row(tc.app, "phish")).flagged_at is not None
    sources.sb_matches = {}
    sources.feed_status, sources.feed = 503, ""
    summary = await cron(tc)
    assert summary["unflagged"] == 1  # phish: Safe Browsing answered "clean" this time
    assert (await link_row(tc.app, "phish")).flagged_at is None
    assert (await link_row(tc.app, "malware")).flagged_at is not None  # kept


async def test_rescan_updates_reason_when_the_source_changes(tc, sources):
    await create(tc, "https://both.example/", "both")
    sources.sb_matches = {"https://both.example/": "MALWARE"}
    await cron(tc)
    first = await link_row(tc.app, "both")
    assert first.flag_reason == "Google Safe Browsing: MALWARE"

    sources.sb_matches, sources.feed = {}, "https://both.example/\n"
    summary = await cron(tc)
    assert (summary["flagged"], summary["unflagged"]) == (0, 0)
    second = await link_row(tc.app, "both")
    assert second.flag_reason == "URLhaus: malware_download"
    assert second.flagged_at == first.flagged_at  # still the time it was first flagged


async def test_rescan_skips_deleted_and_expired_links(tc, sources):
    for code in ("live1", "gone1", "old01"):
        await create(tc, f"http://evil.example/{code}", code)
    assert (await tc.delete(f"{LINKS}/gone1")).status_code == 204
    async with tc.app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == "old01").values(
            expires_at=datetime.now(UTC) - timedelta(days=1)))
        await s.commit()
    sources.feed = "".join(f"http://evil.example/{c}\n" for c in ("live1", "gone1", "old01"))
    summary = await cron(tc)
    assert (summary["scanned"], summary["flagged"]) == (1, 1)
    assert (await link_row(tc.app, "gone1")).flagged_at is None
    assert (await link_row(tc.app, "old01")).flagged_at is None


async def test_rescan_pages_through_all_links(tc, sources, monkeypatch):
    monkeypatch.setattr(threats, "RESCAN_PAGE", 2)
    for i in range(5):
        await create(tc, f"https://site{i}.example/", f"page{i}")
    sources.sb_matches = {"https://site4.example/": "MALWARE"}
    summary = await cron(tc)
    assert (summary["scanned"], summary["flagged"]) == (5, 1)
    assert [len(b) for b in sources.sb_entries()[-3:]] == [2, 2, 1]  # one request per page
    assert (await link_row(tc.app, "page4")).flagged_at is not None


async def test_rescan_does_not_overwrite_a_concurrent_edit(tc, sources, monkeypatch):
    await create(tc, "http://evil.example/x", "racy")
    sources.feed = "http://evil.example/x\n"
    real_scan = threats._scan

    async def scan_while_owner_edits(ctx, urls):
        # The owner changes the URL after the rescan read the page, before it writes.
        async with ctx.db.sessionmaker() as s:
            await s.execute(update(Link).where(Link.code == "racy").values(
                url="https://now-clean.example/"))
            await s.commit()
        return await real_scan(ctx, urls)

    monkeypatch.setattr(threats, "_scan", scan_while_owner_edits)
    summary = await cron(tc)
    assert (summary["scanned"], summary["flagged"]) == (1, 0)  # compare-and-set missed
    row = await link_row(tc.app, "racy")
    assert (row.url, row.flagged_at) == ("https://now-clean.example/", None)


async def test_rescan_respects_time_budget(tc, sources):
    await create(tc, "http://evil.example/x", "late1")
    sources.feed = "http://evil.example/x\n"
    summary = await threats.refresh_and_rescan(tc.app.state.ctx, budget_seconds=-1)
    assert summary["partial"] is True and summary["scanned"] == 0
    assert summary["feed_rows"] == 1  # the refresh itself still happened


# --- cron endpoint -------------------------------------------------------------------------

async def test_cron_endpoint_is_404_while_secret_unset(tmp_path, sources):
    async with scan_client(tmp_path, sources, cron_secret=None) as c:
        r = await c.get(REFRESH, headers=BEARER)
        unknown = await c.get("/api/v1/internal/nothing-here")
    assert r.status_code == 404 and r.json() == unknown.json() == {"detail": "Not Found"}
    assert sources.requests == []


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": CRON}, {"Authorization": f"Bearer {CRON}x"},
     {"Authorization": "Bearer "}, {"Authorization": f"Basic {CRON}"},
     {"Authorization": f"bearer {CRON}"},
     # raw non-ASCII bytes: compare_digest on str would raise TypeError (a 500) here
     {"Authorization": "Bearer ünïcödé".encode()}],
)
async def test_cron_endpoint_requires_the_bearer_secret(tc, sources, headers):
    r = await tc.get(REFRESH, headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert sources.requests == []  # nothing ran


async def test_cron_endpoint_runs_and_reports(tc, sources):
    sources.feed = "http://evil.example/\n"
    r = await tc.get(REFRESH, headers=BEARER)
    assert r.status_code == 200
    assert r.json() == {"feed_rows": 1, "scanned": 0, "flagged": 0, "unflagged": 0,
                        "errors": [], "partial": False}
    assert "internal/threats" not in (await tc.get("/openapi.json")).text  # not advertised


def test_vercel_cron_targets_the_endpoint_through_the_backend_rewrite():
    config = json.loads((Path(__file__).parents[2] / "vercel.json").read_text())
    (job,) = config["crons"]
    assert job["path"] == REFRESH
    minute, hour, *rest = job["schedule"].split()
    assert minute.isdigit() and hour.isdigit() and rest == ["*", "*", "*"]  # daily (Hobby)
    # Vercel Cron requests the path on the production deployment like any visitor, so the
    # FIRST matching top-level rewrite decides where it goes: it must be the backend.
    first = next(r for r in config["rewrites"] if re.fullmatch(r["source"], job["path"]))
    assert first["destination"] == {"service": "backend"}


# --- Docker background loop ----------------------------------------------------------------

async def test_redis_lock_lets_one_run_per_interval(tmp_path, sources):
    redis = FakeAsyncRedis()
    sources.feed = "http://evil.example/\n"
    async with scan_client(tmp_path, sources, redis=redis) as c:
        ctx = c.app.state.ctx
        # Two workers racing for the same tick: exactly one runs.
        results = await asyncio.gather(threats.run_scheduled(ctx, 3600),
                                       threats.run_scheduled(ctx, 3600))
        assert sorted(r is None for r in results) == [False, True]
        assert await threats.run_scheduled(ctx, 3600) is None  # later tick, same interval
        assert len(sources.to(URLHAUS_HOST)) == 1
        # The lock's TTL is the interval: it is the schedule.
        assert 3590 <= await redis.ttl(threats.LOCK_KEY) <= 3600

        await redis.delete(threats.LOCK_KEY)  # interval over
        assert (await threats.run_scheduled(ctx, 3600))["feed_rows"] == 1
        assert len(sources.to(URLHAUS_HOST)) == 2


async def test_scheduled_run_never_raises(tmp_path, sources, monkeypatch, caplog):
    async def boom(ctx, budget_seconds=0):
        raise RuntimeError(f"secret in message {KEY}")

    monkeypatch.setattr(threats, "refresh_and_rescan", boom)
    async with scan_client(tmp_path, sources) as c:  # no Redis: always "wins"
        assert await threats.run_scheduled(c.app.state.ctx, 60) is None
    assert "threat refresh failed (RuntimeError)" in caplog.text
    assert KEY not in caplog.text


async def test_background_loop_runs_after_startup(tmp_path, sources, monkeypatch):
    monkeypatch.setattr(threats, "STARTUP_DELAY_SECONDS", 0)
    sources.feed = "http://evil.example/\n"
    settings = make_settings(tmp_path, urlhaus_auth_key=KEY, threat_refresh_hours=6)
    # Anonymous on purpose: registering a user would race the loop's write on SQLite.
    async with make_client(settings, redis=FakeAsyncRedis(), http=sources.client()) as c:
        await asyncio.wait_for(sources.feed_requested.wait(), timeout=5)
        for _ in range(50):  # let the run finish storing the rows
            if await stored_hashes(c.app):
                break
            await asyncio.sleep(0.05)
        assert await stored_hashes(c.app) == {url_hash("http://evil.example/")}
    # leaving the block ran the lifespan shutdown, which cancels the loop cleanly


@pytest.mark.parametrize(
    ("hours", "vercel"), [(0, False), (-1, False), (6, True)],
)
def test_no_background_loop_when_off_or_on_vercel(tmp_path, hours, vercel):
    settings = make_settings(tmp_path, threat_refresh_hours=hours, vercel=vercel)
    assert threats.start_background(SimpleNamespace(settings=settings)) is None


# --- the "link disabled" page --------------------------------------------------------------

async def flag(app, code: str, reason: str) -> None:
    async with app.state.db.sessionmaker() as s:
        await s.execute(update(Link).where(Link.code == code).values(
            flagged_at=datetime.now(UTC), flag_reason=reason))
        await s.commit()
    await app.state.cache.delete(link_key("sho.rt", code))


async def test_flagged_redirect_serves_inert_disabled_page(tc):
    target = "http://evil.example/payload.exe?id=42"
    await create(tc, target, "trap1")
    await flag(tc.app, "trap1", "URLhaus: malware_download")
    r = await tc.get("/trap1")
    assert r.status_code == 403
    assert "location" not in r.headers
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    body = r.text
    assert "Link disabled" in body and "reported as malicious by URLhaus" in body
    assert "evil.example" not in body and "payload" not in body
    # The one link on the page is "report this link", on BASE_URL (M8 D); never the target.
    assert body.count("href=") == 1 and 'href="http://sho.rt/app/report?url=' in body
    # The cached entry says "flagged" too, and a cache hit serves the same page.
    assert (await tc.app.state.cache.get(link_key("sho.rt", "trap1"))).flagged is True
    assert (await tc.get("/trap1")).status_code == 403


async def test_disabled_page_never_echoes_an_unknown_reason(tc):
    await create(tc, "https://example.com/", "trap2")
    await flag(tc.app, "trap2", "<script>alert(1)</script>: x")
    r = await tc.get("/trap2")
    assert r.status_code == 403
    assert "<script>" not in r.text and "alert" not in r.text
    assert "reported as malicious." in r.text  # generic wording
