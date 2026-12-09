"""M7 D: attaching verified custom domains to the Vercel project.

No test reaches api.vercel.com: every call goes to an httpx.MockTransport that serves
scripted responses and records each request. Unit tests call attach/detach with a minimal
context. The end-to-end tests go through the real API routes (DNS check via FakeResolver,
then Vercel)."""

import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from conftest import login_as, make_client, make_settings
from fastapi import HTTPException
from sqlalchemy import select
from test_domains import FakeResolver, add_domain, verified_domain

from app import logs, vercel_domains
from app.models import Domain

TOKEN = "vercel-test-token-DO-NOT-LOG-4f2a"
PROJECT = "prj_test123"
TEAM = "team_abc"
HOST = "go.example.com"
DOMAINS = "/api/v1/domains"

DOMAIN_PATH = f"/v9/projects/{PROJECT}/domains/{HOST}"
ADD_PATH = f"/v10/projects/{PROJECT}/domains"
VERIFY_PATH = f"/v9/projects/{PROJECT}/domains/{HOST}/verify"

CHALLENGE = {
    "type": "TXT",
    "domain": "_vercel.example.com",
    "value": "vc-domain-verify=go.example.com,61eb769fa1",
    "reason": "pending_domain_verification",
}


def project_domain(verified: bool = True, challenges: list | None = None) -> dict:
    """The shape Vercel returns for a project domain (GET / add / verify)."""
    return {
        "name": HOST, "apexName": "example.com", "projectId": PROJECT,
        "verified": verified, "verification": challenges or [],
    }


def error(code: str, message: str = "") -> dict:
    return {"error": {"code": code, "message": message}}


class FakeVercel:
    """Scripted Vercel API. `routes[(method, path)]` is a response spec, or a list of specs
    consumed in order. A spec is (status, json_body), (status, raw bytes), an exception to
    raise, or an async callable taking the request. Unscripted requests fail the test."""

    def __init__(self, routes: dict | None = None) -> None:
        self.routes = dict(routes or {})
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.method, request.url.path)
        if key not in self.routes:
            raise AssertionError(f"unscripted Vercel call: {request.method} {request.url}")
        spec = self.routes[key]
        if isinstance(spec, list):
            spec = spec.pop(0)
        if isinstance(spec, Exception):
            raise spec
        if callable(spec):
            return await spec(request)
        status, body = spec
        if isinstance(body, bytes):
            return httpx.Response(status, content=body)
        return httpx.Response(status, json=body)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))

    @property
    def calls(self) -> list[tuple[str, str]]:
        return [(r.method, r.url.path) for r in self.requests]


def vercel_settings(tmp_path, **overrides):
    values = {"vercel_api_token": TOKEN, "vercel_project_id": PROJECT, **overrides}
    return make_settings(tmp_path, **values)


def ctx_for(settings, fake: FakeVercel):
    # attach/detach only use settings, http and primary_hosts.
    return SimpleNamespace(settings=settings, http=fake.client(), primary_hosts={"sho.rt"})


async def attach_error(ctx, host: str = HOST) -> HTTPException:
    with pytest.raises(HTTPException) as exc:
        await vercel_domains.attach(ctx, host)
    return exc.value


# --- switched off ------------------------------------------------------------------------

@pytest.mark.parametrize("overrides", [
    {"vercel_api_token": None},
    {"vercel_project_id": None},
    {"vercel_api_token": "", "vercel_project_id": ""},  # docker compose's `${X:-}`
])
async def test_disabled_makes_no_calls(tmp_path, overrides):
    settings = vercel_settings(tmp_path, **overrides)
    assert not vercel_domains.enabled(settings)
    fake = FakeVercel()  # no routes: any call would fail the test
    ctx = ctx_for(settings, fake)
    await vercel_domains.attach(ctx, HOST)
    await vercel_domains.detach(ctx, HOST)
    assert fake.requests == []


# --- attach: success paths -----------------------------------------------------------------

async def test_already_attached_and_verified(tmp_path):
    fake = FakeVercel({("GET", DOMAIN_PATH): (200, project_domain())})
    await vercel_domains.attach(ctx_for(vercel_settings(tmp_path), fake), HOST)
    assert fake.calls == [("GET", DOMAIN_PATH)]


async def test_not_on_project_is_added(tmp_path):
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (404, error("not_found", "Domain not found")),
        ("POST", ADD_PATH): (200, project_domain()),
    })
    await vercel_domains.attach(ctx_for(vercel_settings(tmp_path), fake), HOST)
    assert fake.calls == [("GET", DOMAIN_PATH), ("POST", ADD_PATH)]
    assert fake.requests[1].read() == b'{"name":"go.example.com"}'


async def test_added_unverified_then_verify_succeeds(tmp_path):
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (404, error("not_found")),
        ("POST", ADD_PATH): (200, project_domain(False, [CHALLENGE])),
        ("POST", VERIFY_PATH): (200, project_domain(True)),
    })
    await vercel_domains.attach(ctx_for(vercel_settings(tmp_path), fake), HOST)
    assert fake.calls == [("GET", DOMAIN_PATH), ("POST", ADD_PATH), ("POST", VERIFY_PATH)]


async def test_existing_unverified_then_verify_succeeds(tmp_path):
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (200, project_domain(False, [CHALLENGE])),
        ("POST", VERIFY_PATH): (200, project_domain(True)),
    })
    await vercel_domains.attach(ctx_for(vercel_settings(tmp_path), fake), HOST)
    assert fake.calls == [("GET", DOMAIN_PATH), ("POST", VERIFY_PATH)]


async def test_add_race_400_reads_the_domain_again(tmp_path):
    # Two verify clicks: the other one added the domain between our GET and our POST.
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): [(404, error("not_found")), (200, project_domain())],
        ("POST", ADD_PATH): (400, error("domain_already_in_use", "already on this project")),
    })
    await vercel_domains.attach(ctx_for(vercel_settings(tmp_path), fake), HOST)
    assert fake.calls == [("GET", DOMAIN_PATH), ("POST", ADD_PATH), ("GET", DOMAIN_PATH)]


# --- attach: the user has to act (422 / 409) ----------------------------------------------

async def test_verify_fails_422_names_the_txt_record(tmp_path):
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (200, project_domain(False, [CHALLENGE])),
        ("POST", VERIFY_PATH): (400, error("missing_txt_record", "TXT record not found")),
    })
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 422
    assert isinstance(e.detail, str)
    assert e.detail == (
        "Vercel needs one more DNS record before it can serve go.example.com: "
        "TXT _vercel.example.com = vc-domain-verify=go.example.com,61eb769fa1"
        " — add it, then verify again"
    )


async def test_new_domain_needing_txt_is_left_on_the_project(tmp_path):
    # Added, challenge not met: 422, and no DELETE (the pending entry holds the challenge).
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (404, error("not_found")),
        ("POST", ADD_PATH): (200, project_domain(False, [CHALLENGE])),
        ("POST", VERIFY_PATH): (409, error("domain_not_verified")),
    })
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 422 and CHALLENGE["value"] in e.detail
    assert "DELETE" not in {m for m, _ in fake.calls}


async def test_verify_200_but_still_unverified_uses_fresh_challenges(tmp_path):
    fresh = {**CHALLENGE, "value": "vc-domain-verify=go.example.com,fresh"}
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (200, project_domain(False, [CHALLENGE])),
        ("POST", VERIFY_PATH): (200, project_domain(False, [fresh])),
    })
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 422 and "fresh" in e.detail and "61eb769fa1" not in e.detail


async def test_several_challenges_are_all_listed(tmp_path):
    other = {"type": "TXT", "domain": "_vercel.go.example.com", "value": "vc-domain-verify=x"}
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (200, project_domain(False, [CHALLENGE, other])),
        ("POST", VERIFY_PATH): (400, error("missing_txt_record")),
    })
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 422
    assert "one of these DNS records" in e.detail
    assert "TXT _vercel.example.com = vc-domain-verify=go.example.com,61eb769fa1; " in e.detail
    assert "TXT _vercel.go.example.com = vc-domain-verify=x" in e.detail


async def test_unverified_without_a_challenge_is_still_422(tmp_path):
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (200, project_domain(False, [])),
        ("POST", VERIFY_PATH): (400, error("missing_txt_record")),
    })
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 422 and "try again in a few minutes" in e.detail


async def test_add_conflict_is_409(tmp_path):
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (404, error("not_found")),
        ("POST", ADD_PATH): (409, error(
            "domain_already_in_use", "The domain is already assigned to another Vercel project"
        )),
    })
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 409
    assert e.detail.startswith("go.example.com is already used by another Vercel project")


# --- attach: Vercel / network problems (502) ----------------------------------------------

@pytest.mark.parametrize("status", [500, 502, 503])
async def test_server_error_is_502(tmp_path, status):
    fake = FakeVercel({("GET", DOMAIN_PATH): (status, error("internal_error", "boom"))})
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 502
    assert e.detail == f"Vercel API error (HTTP {status}, internal_error); try again later"


@pytest.mark.parametrize("status", [401, 402, 403, 429])
async def test_account_errors_are_502(tmp_path, status):
    fake = FakeVercel({("GET", DOMAIN_PATH): (status, error("forbidden", "Not authorized"))})
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 502 and f"HTTP {status}" in e.detail


@pytest.mark.parametrize("status", [401, 403, 429, 500])
async def test_account_errors_on_verify_are_502_not_422(tmp_path, status):
    # A bad token must never be reported as "add a DNS record".
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (200, project_domain(False, [CHALLENGE])),
        ("POST", VERIFY_PATH): (status, error("forbidden")),
    })
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 502


async def test_add_other_400_is_502(tmp_path):
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): [(404, error("not_found")), (404, error("not_found"))],
        ("POST", ADD_PATH): (400, error("invalid_domain", "The domain is not valid")),
    })
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 502 and "HTTP 400, invalid_domain" in e.detail


async def test_wrong_project_or_missing_team_is_502(tmp_path):
    # Without ?teamId= a team project is "not found": the add 404s too, so it isn't success.
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (404, error("not_found", "Project not found")),
        ("POST", ADD_PATH): (404, error("not_found", "Project not found")),
    })
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 502 and "HTTP 404" in e.detail


@pytest.mark.parametrize("exc", [
    httpx.ConnectTimeout("timed out"), httpx.ReadTimeout("timed out"),
    httpx.ConnectError("connection refused"),
])
async def test_network_errors_are_502(tmp_path, exc):
    fake = FakeVercel({("GET", DOMAIN_PATH): exc})
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 502
    assert e.detail == (
        f"could not reach the Vercel API ({type(exc).__name__}); try again later"
    )


@pytest.mark.parametrize("body", [b"<html>not json</html>", b"[1, 2]", b""])
async def test_invalid_json_is_502(tmp_path, body):
    fake = FakeVercel({("GET", DOMAIN_PATH): (200, body)})
    e = await attach_error(ctx_for(vercel_settings(tmp_path), fake))
    assert e.status_code == 502 and "invalid response" in e.detail


async def test_redirect_is_not_followed(tmp_path):
    # The shared client never follows redirects; a 3xx is just an unexpected answer.
    fake = FakeVercel({("GET", DOMAIN_PATH): (307, {})})
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake), follow_redirects=False)
    ctx = SimpleNamespace(settings=vercel_settings(tmp_path), http=client, primary_hosts=set())
    e = await attach_error(ctx)
    assert e.status_code == 502 and fake.calls == [("GET", DOMAIN_PATH)]


# --- request shape: auth, team id, quoting, secrecy -----------------------------------------

async def test_authorization_header_and_no_team_param(tmp_path):
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (404, error("not_found")),
        ("POST", ADD_PATH): (200, project_domain()),
    })
    await vercel_domains.attach(ctx_for(vercel_settings(tmp_path), fake), HOST)
    for r in fake.requests:
        assert r.headers["authorization"] == f"Bearer {TOKEN}"
        assert str(r.url).startswith("https://api.vercel.com/")
        assert r.url.query == b""  # no teamId for a personal-account project


async def test_team_id_is_sent_on_every_call(tmp_path):
    fake = FakeVercel({
        ("GET", DOMAIN_PATH): (200, project_domain(False, [CHALLENGE])),
        ("POST", VERIFY_PATH): (200, project_domain(True)),
        ("DELETE", DOMAIN_PATH): (200, {}),
    })
    ctx = ctx_for(vercel_settings(tmp_path, vercel_team_id=TEAM), fake)
    await vercel_domains.attach(ctx, HOST)
    await vercel_domains.detach(ctx, HOST)
    assert len(fake.requests) == 3
    assert all(r.url.params["teamId"] == TEAM for r in fake.requests)


async def test_hostname_and_project_are_quoted(tmp_path):
    # Not a hostname the app would accept. Quoting must keep it inside one path segment.
    weird = "evil.com/../../v2/user?x=1#y"
    project = "prj/../other"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=project_domain())

    ctx = SimpleNamespace(
        settings=vercel_settings(tmp_path, vercel_project_id=project),
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        primary_hosts=set(),
    )
    await vercel_domains.attach(ctx, weird)
    assert seen[0].url.raw_path == (
        b"/v9/projects/prj%2F..%2Fother/domains/evil.com%2F..%2F..%2Fv2%2Fuser%3Fx%3D1%23y"
    )


async def test_token_never_logged_or_returned(tmp_path, caplog):
    settings = vercel_settings(tmp_path)
    assert TOKEN not in repr(settings)
    scenarios = [
        {("GET", DOMAIN_PATH): (500, error("internal_error", "boom"))},
        {("GET", DOMAIN_PATH): (401, error("forbidden", "Invalid token"))},
        {("GET", DOMAIN_PATH): httpx.ConnectTimeout("timed out")},
        {("GET", DOMAIN_PATH): (200, b"not json")},
        {("GET", DOMAIN_PATH): (404, {}), ("POST", ADD_PATH): (409, error("conflict"))},
        {("GET", DOMAIN_PATH): (200, project_domain(False, [CHALLENGE])),
         ("POST", VERIFY_PATH): (400, error("missing_txt_record"))},
    ]
    details = []
    with caplog.at_level(logging.DEBUG):
        for routes in scenarios:
            e = await attach_error(ctx_for(settings, FakeVercel(routes)))
            details.append(str(e.detail))
        for spec in [(500, error("internal_error")), httpx.ReadTimeout("slow")]:
            await vercel_domains.detach(
                ctx_for(settings, FakeVercel({("DELETE", DOMAIN_PATH): spec})), HOST
            )
    assert caplog.records  # the failures above were logged...
    assert TOKEN not in caplog.text  # ...without the token
    assert all(TOKEN not in d for d in details)


# --- detach --------------------------------------------------------------------------------

@pytest.mark.parametrize("status", [200, 204, 404])
async def test_detach_ok_statuses(tmp_path, status, caplog):
    fake = FakeVercel({("DELETE", DOMAIN_PATH): (status, {} if status != 204 else b"")})
    with caplog.at_level(logging.WARNING):
        await vercel_domains.detach(ctx_for(vercel_settings(tmp_path), fake), HOST)
    assert fake.calls == [("DELETE", DOMAIN_PATH)]
    assert caplog.records == []


@pytest.mark.parametrize("spec", [
    (500, error("internal_error")), (403, error("forbidden")), httpx.ConnectTimeout("t"),
    RuntimeError("something unexpected"),  # not an httpx error: still must not raise
])
async def test_detach_never_raises(tmp_path, spec, caplog):
    fake = FakeVercel({("DELETE", DOMAIN_PATH): spec})
    with caplog.at_level(logging.WARNING):
        await vercel_domains.detach(ctx_for(vercel_settings(tmp_path), fake), HOST)
    assert fake.calls == [("DELETE", DOMAIN_PATH)]
    assert any(HOST in r.getMessage() for r in caplog.records)


async def test_detach_refuses_primary_hosts(tmp_path):
    fake = FakeVercel()
    ctx = SimpleNamespace(
        settings=vercel_settings(tmp_path), http=fake.client(),
        primary_hosts={"sho.rt", "sho-rt.vercel.app"},
    )
    await vercel_domains.detach(ctx, "sho.rt")
    await vercel_domains.detach(ctx, "sho-rt.vercel.app")
    assert fake.requests == []


# --- end to end through the API ------------------------------------------------------------

@asynccontextmanager
async def api_with(tmp_path, routes: dict | None = None):
    """A logged-in client whose app uses a FakeVercel (scripted with `routes`) for the
    Vercel API and a FakeResolver (`c.dns`) for DNS. Yields (client, fake)."""
    fake = FakeVercel(routes)
    async with make_client(vercel_settings(tmp_path), http=fake.client()) as c:
        await login_as(c)
        c.dns = FakeResolver()
        c.app.state.resolver = c.dns
        yield c, fake


def pass_dns(c, d: dict) -> None:
    c.dns.txt_records[d["txt_name"]] = [d["txt_value"]]
    c.dns.cnames[d["hostname"]] = ["sho.rt"]


async def listed(c) -> dict:
    return {d["hostname"]: d for d in (await c.get(DOMAINS)).json()["items"]}


async def test_verify_endpoint_attaches_to_vercel(tmp_path):
    async with api_with(tmp_path, {
        ("GET", DOMAIN_PATH): (404, error("not_found")),
        ("POST", ADD_PATH): (200, project_domain()),
    }) as (c, fake):
        d = await verified_domain(c, c.dns)
        assert d["verified"] is True and d["verified_at"]
        assert fake.calls == [("GET", DOMAIN_PATH), ("POST", ADD_PATH)]
        # Already verified: verifying again doesn't call Vercel again.
        assert (await c.post(f"{DOMAINS}/{d['id']}/verify")).status_code == 200
        assert len(fake.requests) == 2


async def test_dns_failure_never_reaches_vercel(tmp_path):
    async with api_with(tmp_path) as (c, fake):  # no routes: a Vercel call fails the test
        d = await add_domain(c)
        r = await c.post(f"{DOMAINS}/{d['id']}/verify")
        assert r.status_code == 422 and r.json()["detail"].startswith("verification failed")
        assert fake.requests == []


async def test_verify_endpoint_conflict_keeps_domain_unverified(tmp_path):
    async with api_with(tmp_path, {
        ("GET", DOMAIN_PATH): (404, error("not_found")),
        ("POST", ADD_PATH): (409, error("domain_already_in_use")),
    }) as (c, _):
        d = await add_domain(c)
        pass_dns(c, d)
        r = await c.post(f"{DOMAINS}/{d['id']}/verify")
        assert r.status_code == 409
        assert "already used by another Vercel project" in r.json()["detail"]
        assert (await listed(c))[HOST]["verified"] is False
        assert (await c.get("/promo", headers={"Host": HOST})).status_code == 404


async def test_verify_endpoint_txt_needed_then_retry_succeeds(tmp_path):
    async with api_with(tmp_path, {
        ("GET", DOMAIN_PATH): [(404, error("not_found")),
                               (200, project_domain(False, [CHALLENGE]))],
        ("POST", ADD_PATH): (200, project_domain(False, [CHALLENGE])),
        ("POST", VERIFY_PATH): [(400, error("missing_txt_record")),
                                (200, project_domain(True))],
    }) as (c, _):
        d = await add_domain(c)
        pass_dns(c, d)
        r = await c.post(f"{DOMAINS}/{d['id']}/verify")
        assert r.status_code == 422
        assert "TXT _vercel.example.com = vc-domain-verify=go.example.com,61eb769fa1" in (
            r.json()["detail"]
        )
        assert (await listed(c))[HOST]["verified"] is False
        # The user adds Vercel's record and clicks Verify again.
        r = await c.post(f"{DOMAINS}/{d['id']}/verify")
        assert r.status_code == 200 and r.json()["verified"] is True


async def test_verify_endpoint_vercel_down_is_502(tmp_path):
    routes = {("GET", DOMAIN_PATH): httpx.ConnectTimeout("timed out")}
    async with api_with(tmp_path, routes) as (c, _):
        d = await add_domain(c)
        pass_dns(c, d)
        r = await c.post(f"{DOMAINS}/{d['id']}/verify")
        assert r.status_code == 502 and "could not reach the Vercel API" in r.json()["detail"]
        assert (await listed(c))[HOST]["verified"] is False


async def test_delete_verified_domain_detaches_after_local_delete(tmp_path):
    seen_in_db: list[bool] = []

    async def on_delete(request: httpx.Request) -> httpx.Response:
        # Runs as a background task: by now the row is already gone locally.
        async with c.app.state.db.sessionmaker() as s:
            row = await s.scalar(select(Domain).where(Domain.hostname == HOST))
        seen_in_db.append(row is not None)
        return httpx.Response(200, json={})

    async with api_with(tmp_path, {
        ("GET", DOMAIN_PATH): (200, project_domain()),
        ("DELETE", DOMAIN_PATH): on_delete,
    }) as (c, fake):
        d = await verified_domain(c, c.dns)
        r = await c.delete(f"{DOMAINS}/{d['id']}")
        assert r.status_code == 204
        assert fake.calls[-1] == ("DELETE", DOMAIN_PATH)
        assert seen_in_db == [False]


async def test_delete_verified_domain_vercel_500_still_204(tmp_path, caplog):
    async with api_with(tmp_path, {
        ("GET", DOMAIN_PATH): (200, project_domain()),
        ("DELETE", DOMAIN_PATH): (500, error("internal_error")),
    }) as (c, fake):
        d = await verified_domain(c, c.dns)
        with caplog.at_level(logging.WARNING):
            r = await c.delete(f"{DOMAINS}/{d['id']}")
        assert r.status_code == 204
        assert ("DELETE", DOMAIN_PATH) in fake.calls
        assert "could not detach go.example.com" in caplog.text
        assert HOST not in await listed(c)


async def test_delete_unverified_domain_makes_no_vercel_call(tmp_path):
    async with api_with(tmp_path) as (c, fake):  # no routes: a Vercel call fails the test
        d = await add_domain(c)
        assert (await c.delete(f"{DOMAINS}/{d['id']}")).status_code == 204
        assert fake.requests == []


# --- backfill CLI --------------------------------------------------------------------------

OTHER = "links.example.org"


async def test_backfill_attaches_verified_custom_domains(tmp_path):
    settings = vercel_settings(tmp_path)
    attach_routes = {
        ("GET", DOMAIN_PATH): (200, project_domain()),
        ("GET", f"/v9/projects/{PROJECT}/domains/{OTHER}"): (200, project_domain()),
    }
    async with make_client(settings, http=FakeVercel(attach_routes).client()) as c:
        await login_as(c)
        c.app.state.resolver = dns = FakeResolver()
        await verified_domain(c, dns, HOST)
        await verified_domain(c, dns, OTHER)
        await add_domain(c, "pending.example.net")  # unverified: never backfilled
        before = {h: d["verified_at"] for h, d in (await listed(c)).items()}

        fake = FakeVercel({
            ("GET", DOMAIN_PATH): (200, project_domain()),  # attached by hand earlier
            ("GET", f"/v9/projects/{PROJECT}/domains/{OTHER}"): (404, error("not_found")),
            ("POST", ADD_PATH): (409, error("domain_already_in_use")),
        })
        lines: list[str] = []
        failures = await vercel_domains.backfill(
            settings, fake.client(), c.app.state.db.sessionmaker, out=lines.append
        )
        assert failures == 1
        assert lines == [
            "go.example.com: already attached",
            ("links.example.org: FAILED (409) links.example.org is already used by another "
             "Vercel project; remove it there first, then verify again"),
            "2 verified custom domain(s), 1 failed",
        ]
        # The primary host and the unverified domain were never sent to Vercel.
        assert {r.url.path.rsplit("/", 1)[-1] for r in fake.requests} == {HOST, OTHER, "domains"}
        # verified_at is untouched, even for the failure.
        assert {h: d["verified_at"] for h, d in (await listed(c)).items()} == before


async def test_backfill_dry_run_only_reads(tmp_path):
    settings = vercel_settings(tmp_path)
    async with make_client(settings, http=FakeVercel({
        ("GET", DOMAIN_PATH): (200, project_domain()),
    }).client()) as c:
        await login_as(c)
        c.app.state.resolver = dns = FakeResolver()
        await verified_domain(c, dns, HOST)

    # Through run_backfill: its own Database + client on the same SQLite file.
    fake = FakeVercel({("GET", DOMAIN_PATH): (404, error("not_found"))})
    failures = await vercel_domains.run_backfill(
        settings, dry_run=True, transport=httpx.MockTransport(fake)
    )
    assert failures == 0
    assert fake.calls == [("GET", DOMAIN_PATH)]  # read-only: no POST


async def test_backfill_dry_run_output(tmp_path, capsys):
    settings = vercel_settings(tmp_path)
    async with make_client(settings, http=FakeVercel({
        ("GET", DOMAIN_PATH): (200, project_domain()),
    }).client()) as c:
        await login_as(c)
        c.app.state.resolver = dns = FakeResolver()
        await verified_domain(c, dns, HOST)
    capsys.readouterr()
    # The real CLI is its own process and has no JSON log handler on stdout; here create_app
    # (above) installed one for the rest of the process.
    logs.reset_logging()
    fake = FakeVercel({("GET", DOMAIN_PATH): (200, project_domain(False, [CHALLENGE]))})
    await vercel_domains.run_backfill(settings, True, transport=httpx.MockTransport(fake))
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "go.example.com: on the project but not verified by Vercel (would ask Vercel to verify)",
        "1 verified custom domain(s), 0 failed (dry run: nothing changed)",
    ]


def test_cli_requires_backfill_flag_and_configuration(tmp_path, monkeypatch, capsys):
    assert vercel_domains.main([]) == 2  # prints help
    assert "--backfill" in capsys.readouterr().out
    monkeypatch.setattr(vercel_domains, "get_settings", lambda: make_settings(tmp_path))
    assert vercel_domains.main(["--backfill"]) == 2
    assert "VERCEL_API_TOKEN and VERCEL_PROJECT_ID" in capsys.readouterr().err
