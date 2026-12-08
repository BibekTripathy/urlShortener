"""M5a: custom domains — CRUD, DNS verification (mocked resolver), Host-based redirects,
per-host cache keys, loop check, ownership, the Caddy `allowed` endpoint."""

import pytest
from conftest import auth_headers, link_id, login_as, make_client, make_settings, register
from fakeredis import FakeAsyncRedis
from sqlalchemy import func, select

from app import service
from app.cache import TOMBSTONE
from app.clicks import flush
from app.domains import check_dns, normalize_hostname, request_host
from app.models import Click, Domain, Link

DOMAINS = "/api/v1/domains"
LINKS = "/api/v1/links"
HOST = "go.example.com"


class FakeResolver:
    def __init__(self) -> None:
        self.txt_records: dict[str, list[str]] = {}
        self.cnames: dict[str, list[str]] = {}
        self.addrs: dict[str, set[str]] = {}
        self.queries: list[str] = []

    async def txt(self, name: str) -> list[str]:
        self.queries.append(f"TXT {name}")
        return self.txt_records.get(name, [])

    async def cname(self, name: str) -> list[str]:
        self.queries.append(f"CNAME {name}")
        return self.cnames.get(name, [])

    async def addresses(self, name: str) -> set[str]:
        self.queries.append(f"A {name}")
        return self.addrs.get(name, set())


@pytest.fixture
def dns(auth_client) -> FakeResolver:
    fake = FakeResolver()
    auth_client.app.state.resolver = fake
    return fake


async def add_domain(client, host: str = HOST, headers=None) -> dict:
    r = await client.post(DOMAINS, json={"hostname": host}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


async def verified_domain(client, dns: FakeResolver, host: str = HOST, headers=None) -> dict:
    d = await add_domain(client, host, headers)
    dns.txt_records[d["txt_name"]] = [d["txt_value"]]
    dns.cnames[host] = ["sho.rt"]
    r = await client.post(f"{DOMAINS}/{d['id']}/verify", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["verified"] is True
    return r.json()


async def shorten(client, headers=None, **body) -> dict:
    r = await client.post(LINKS, json=body, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def on(host: str) -> dict:
    return {"Host": host}


# --- CRUD ---------------------------------------------------------------------------------

async def test_add_and_list_domain(auth_client):
    d = await add_domain(auth_client, "  Go.Example.COM. ")
    assert d["hostname"] == HOST and d["verified"] is False and d["verified_at"] is None
    assert d["txt_name"] == f"_shrt-verify.{HOST}"
    assert d["txt_value"].startswith("shrt-") and len(d["txt_value"]) > 20
    assert d["cname_target"] == "sho.rt"

    listed = (await auth_client.get(DOMAINS)).json()
    assert listed["items"] == [d]
    assert listed["primary"] == {
        "id": auth_client.app.state.primary_domain_id, "hostname": "sho.rt"
    }
    assert (await auth_client.post(DOMAINS, json={"hostname": HOST})).status_code == 409


@pytest.mark.parametrize("hostname", [
    "", "   ", "https://go.example.com", "go.example.com:8080", "go.example.com/path",
    "user@go.example.com", "go.example.com?x", "1.2.3.4", "[::1]", "::1", "sho.rt", "SHO.RT.",
    "localhost", "-go.example.com", "go-.example.com", "go..example.com", "go.example.123",
    "a" * 64 + ".com", "go_x.example.com", "go example.com",
])
async def test_hostname_validation(auth_client, hostname):
    r = await auth_client.post(DOMAINS, json={"hostname": hostname})
    assert r.status_code == 422, (hostname, r.text)


def test_normalize_hostname_idn_and_case():
    assert normalize_hostname("Bücher.Example", "sho.rt") == "xn--bcher-kva.example"
    assert normalize_hostname("A.B.example.org.", "sho.rt") == "a.b.example.org"


def test_request_host_parsing():
    assert request_host("Go.Example.com:8443") == HOST
    assert request_host("go.example.com.") == HOST
    assert request_host("[::1]:80") == "::1"
    assert request_host("") == request_host(None) == ""


async def test_domains_require_login_and_csrf(client):
    assert (await client.get(DOMAINS)).status_code == 401
    assert (await client.post(DOMAINS, json={"hostname": HOST})).status_code == 401
    token = await register(client)
    r = await client.post(DOMAINS, json={"hostname": HOST}, headers=auth_headers(token, False))
    assert r.status_code == 403


async def test_domain_taken_by_other_user(client):
    alice = auth_headers(await register(client, "alice@example.com"))
    bob = auth_headers(await register(client, "bob@example.com"))
    await add_domain(client, HOST, alice)
    r = await client.post(DOMAINS, json={"hostname": HOST}, headers=bob)
    assert r.status_code == 409
    assert (await client.get(DOMAINS, headers=bob)).json()["items"] == []


# --- verification -----------------------------------------------------------------------

async def test_verify_success(auth_client, dns):
    d = await verified_domain(auth_client, dns)
    assert d["verified_at"] is not None
    assert f"TXT _shrt-verify.{HOST}" in dns.queries and f"CNAME {HOST}" in dns.queries
    # idempotent: no DNS lookups once verified
    dns.queries.clear()
    r = await auth_client.post(f"{DOMAINS}/{d['id']}/verify")
    assert r.status_code == 200 and r.json()["verified"] and dns.queries == []


async def test_verify_missing_txt(auth_client, dns):
    d = await add_domain(auth_client)
    dns.cnames[HOST] = ["sho.rt"]
    r = await auth_client.post(f"{DOMAINS}/{d['id']}/verify")
    assert r.status_code == 422 and "not found" in r.json()["detail"]
    assert (await auth_client.get(DOMAINS)).json()["items"][0]["verified"] is False


async def test_verify_wrong_token(auth_client, dns):
    d = await add_domain(auth_client)
    dns.txt_records[d["txt_name"]] = ["shrt-not-the-token", "v=spf1 -all"]
    dns.cnames[HOST] = ["sho.rt"]
    r = await auth_client.post(f"{DOMAINS}/{d['id']}/verify")
    assert r.status_code == 422 and "verification token" in r.json()["detail"]


async def test_verify_requires_cname_or_matching_address(auth_client, dns):
    d = await add_domain(auth_client)
    dns.txt_records[d["txt_name"]] = [d["txt_value"]]
    dns.cnames[HOST] = ["elsewhere.example"]
    r = await auth_client.post(f"{DOMAINS}/{d['id']}/verify")
    assert r.status_code == 422 and "CNAME to sho.rt" in r.json()["detail"]

    dns.addrs[HOST] = {"203.0.113.9"}  # A record, but not ours
    dns.addrs["sho.rt"] = {"203.0.113.1"}
    assert (await auth_client.post(f"{DOMAINS}/{d['id']}/verify")).status_code == 422

    dns.addrs[HOST] = {"203.0.113.1"}  # A record matching the service host: accepted
    r = await auth_client.post(f"{DOMAINS}/{d['id']}/verify")
    assert r.status_code == 200 and r.json()["verified"]


async def test_check_dns_quoted_txt_and_custom_target():
    fake = FakeResolver()
    fake.txt_records["_shrt-verify.a.example"] = ['"tok"']
    fake.cnames["a.example"] = ["edge.sho.rt"]
    assert await check_dns(fake, "a.example", "tok", "edge.sho.rt") is None
    assert await check_dns(fake, "a.example", "tok", "sho.rt") is not None


async def test_cname_target_setting(tmp_path):
    s = make_settings(tmp_path, custom_domain_target="edge.sho.rt.")
    async with make_client(s) as c:
        await login_as(c)
        fake = FakeResolver()
        c.app.state.resolver = fake
        d = await add_domain(c)
        assert d["cname_target"] == "edge.sho.rt"
        fake.txt_records[d["txt_name"]] = [d["txt_value"]]
        fake.cnames[HOST] = ["edge.sho.rt"]
        assert (await c.post(f"{DOMAINS}/{d['id']}/verify")).status_code == 200


# --- ownership --------------------------------------------------------------------------

async def test_other_users_domain_is_404(client):
    fake = FakeResolver()
    client.app.state.resolver = fake
    alice = auth_headers(await register(client, "alice@example.com"))
    bob = auth_headers(await register(client, "bob@example.com"))
    d = await verified_domain(client, fake, HOST, alice)

    assert (await client.post(f"{DOMAINS}/{d['id']}/verify", headers=bob)).status_code == 404
    assert (await client.delete(f"{DOMAINS}/{d['id']}", headers=bob)).status_code == 404
    r = await client.post(LINKS, json={"url": "https://b.com", "domain_id": d["id"]},
                          headers=bob)
    assert r.status_code == 404
    r = await client.post(LINKS, json={"url": "https://b.com", "domain_id": 9999}, headers=bob)
    assert r.status_code == 404
    # the primary domain is nobody's to verify or delete
    primary = client.app.state.primary_domain_id
    assert (await client.delete(f"{DOMAINS}/{primary}", headers=alice)).status_code == 404
    assert (await client.post(f"{DOMAINS}/{primary}/verify", headers=alice)).status_code == 404
    # alice can use hers
    link = await shorten(client, alice, url="https://a.com", domain_id=d["id"])
    assert link["domain"] == HOST


async def test_unverified_domain_cannot_get_links(auth_client):
    d = await add_domain(auth_client)
    r = await auth_client.post(LINKS, json={"url": "https://a.com", "domain_id": d["id"]})
    assert r.status_code == 422 and "not verified" in r.json()["detail"]


async def test_primary_domain_id_explicit_and_default(auth_client):
    primary = auth_client.app.state.primary_domain_id
    a = await shorten(auth_client, url="https://a.com")
    b = await shorten(auth_client, url="https://b.com", domain_id=primary)
    for link in (a, b):
        assert link["domain_id"] == primary and link["domain"] == "sho.rt"
        assert link["short_url"] == f"http://sho.rt/{link['code']}"


# --- redirects by Host ------------------------------------------------------------------

async def test_custom_domain_link_redirects_only_on_its_host(auth_client, dns):
    d = await verified_domain(auth_client, dns)
    link = await shorten(auth_client, url="https://target.example/", alias="promo",
                         domain_id=d["id"])
    assert link["short_url"] == f"http://{HOST}/promo" and link["domain_id"] == d["id"]

    rr = await auth_client.get("/promo", headers=on(HOST))
    assert rr.status_code == 302 and rr.headers["location"] == "https://target.example/"
    rr = await auth_client.get("/promo", headers=on("GO.example.com:443"))  # case/port
    assert rr.status_code == 302
    assert (await auth_client.get("/promo")).status_code == 404  # not on the primary host
    assert (await auth_client.get("/promo", headers=on("other.example"))).status_code == 404


async def test_unverified_host_404(auth_client, dns):
    d = await add_domain(auth_client)
    async with auth_client.app.state.db.sessionmaker() as s:  # a link on it (bypassing the API)
        user_id = (await s.scalar(select(Domain.owner_id).where(Domain.id == d["id"])))
        s.add(Link(code="early", url="https://e.com", clicks=0, owner_id=user_id,
                   domain_id=d["id"]))
        await s.commit()
    assert (await auth_client.get("/early", headers=on(HOST))).status_code == 404
    assert await auth_client.app.state.cache.get(f"{HOST}:early") is None
    assert (await auth_client.get("/", headers=on(HOST))).status_code == 404

    dns.txt_records[d["txt_name"]] = [d["txt_value"]]
    dns.cnames[HOST] = ["sho.rt"]
    assert (await auth_client.post(f"{DOMAINS}/{d['id']}/verify")).status_code == 200
    assert (await auth_client.get("/early", headers=on(HOST))).status_code == 302


async def test_same_code_on_two_domains(auth_client, dns):
    d = await verified_domain(auth_client, dns)
    main = await shorten(auth_client, url="https://main.example/", alias="promo")
    custom = await shorten(auth_client, url="https://custom.example/", alias="promo",
                           domain_id=d["id"])
    assert main["short_url"] == "http://sho.rt/promo"
    assert custom["short_url"] == f"http://{HOST}/promo"
    # still unique per domain
    r = await auth_client.post(LINKS, json={"url": "https://x.com", "alias": "promo",
                                            "domain_id": d["id"]})
    assert r.status_code == 409

    assert (await auth_client.get("/promo")).headers["location"] == "https://main.example/"
    assert (await auth_client.get("/promo", headers=on(HOST))).headers["location"] \
        == "https://custom.example/"

    # owner endpoints: ambiguous without ?domain_id=
    for path in ("", "/stats", "/qr"):
        assert (await auth_client.get(f"{LINKS}/promo{path}")).status_code == 409, path
    assert (await auth_client.patch(f"{LINKS}/promo", json={"url": "https://x.com"})) \
        .status_code == 409
    assert (await auth_client.delete(f"{LINKS}/promo")).status_code == 409
    primary = auth_client.app.state.primary_domain_id
    info = (await auth_client.get(f"{LINKS}/promo?domain_id={d['id']}")).json()
    assert info["url"] == "https://custom.example/" and info["domain"] == HOST
    info = (await auth_client.get(f"{LINKS}/promo?domain_id={primary}")).json()
    assert info["url"] == "https://main.example/"
    assert (await auth_client.get(f"{LINKS}/promo?domain_id=9999")).status_code == 404

    # clicks are attributed to the right link
    custom_id = await link_id(auth_client.app, "promo", d["id"])
    main_id = await link_id(auth_client.app, "promo")
    assert custom_id != main_id
    await auth_client.get("/promo", headers=on(HOST))
    await auth_client.get("/promo", headers=on(HOST))
    await auth_client.get("/promo")
    clicks = auth_client.app.state.clicks
    # 3 and 2: the Location checks above were one redirect on each host already
    assert (await clicks.pending(custom_id), await clicks.pending(main_id)) == (3, 2)
    await flush(clicks, auth_client.app.state.db.sessionmaker)
    stats = (await auth_client.get(f"{LINKS}/promo/stats?domain_id={d['id']}")).json()
    assert stats["total"] == 3
    listed = {i["domain"]: i["clicks"] for i in (await auth_client.get(LINKS)).json()["items"]}
    assert listed == {HOST: 3, "sho.rt": 2}

    # QR encodes the custom-domain short URL
    qr = await auth_client.get(f"{LINKS}/promo/qr?domain_id={d['id']}")
    assert qr.status_code == 200 and f"http://{HOST}/promo?src=qr" in qr.text


async def test_cache_isolation_and_targeted_invalidation(auth_client, dns):
    d = await verified_domain(auth_client, dns)
    await shorten(auth_client, url="https://main.example/", alias="promo")
    await shorten(auth_client, url="https://custom.example/", alias="promo", domain_id=d["id"])
    cache = auth_client.app.state.cache
    await auth_client.get("/promo")
    await auth_client.get("/promo", headers=on(HOST))
    assert (await cache.get("sho.rt:promo"))[0] == "https://main.example/"
    assert (await cache.get(f"{HOST}:promo"))[0] == "https://custom.example/"
    # an unknown host never sees another host's cached entry
    assert (await auth_client.get("/promo", headers=on("evil.example"))).status_code == 404
    assert await cache.get("evil.example:promo") is None

    # editing the custom link rewrites only its host's key (with the new state)
    r = await auth_client.patch(f"{LINKS}/promo?domain_id={d['id']}",
                                json={"url": "https://custom2.example/"})
    assert r.status_code == 200 and r.json()["domain"] == HOST
    assert (await cache.get(f"{HOST}:promo"))[0] == "https://custom2.example/"
    assert (await cache.get("sho.rt:promo"))[0] == "https://main.example/"
    assert (await auth_client.get("/promo", headers=on(HOST))).headers["location"] \
        == "https://custom2.example/"

    # deleting it: tombstone on that host only (written by the delete itself)
    r = await auth_client.delete(f"{LINKS}/promo?domain_id={d['id']}")
    assert r.status_code == 204
    assert await cache.get(f"{HOST}:promo") == TOMBSTONE
    assert (await cache.get("sho.rt:promo"))[0] == "https://main.example/"
    assert (await auth_client.get("/promo", headers=on(HOST))).status_code == 410
    assert await cache.get(f"{HOST}:promo") == TOMBSTONE
    assert (await auth_client.get("/promo")).headers["location"] == "https://main.example/"
    # now unambiguous again
    assert (await auth_client.get(f"{LINKS}/promo")).json()["domain"] == "sho.rt"


async def test_redis_cache_keys_per_host(tmp_path):
    redis = FakeAsyncRedis()
    async with make_client(make_settings(tmp_path, "r.db"), redis=redis) as c:
        await login_as(c)
        fake = FakeResolver()
        c.app.state.resolver = fake
        d = await verified_domain(c, fake)
        await shorten(c, url="https://custom.example/", alias="promo", domain_id=d["id"])
        assert await redis.get(f"l2:{HOST}:promo") is not None
        assert await redis.get("l2:sho.rt:promo") is None
        assert (await c.get("/promo", headers=on(HOST))).status_code == 302
        assert (await c.delete(f"{DOMAINS}/{d['id']}?delete_links=true")).status_code == 204
        assert await redis.keys(f"l2:{HOST}:*") == []
        assert (await c.get("/promo", headers=on(HOST))).status_code == 404


# --- loop check -------------------------------------------------------------------------

async def test_loop_check_covers_verified_domains(auth_client, dns):
    d = await add_domain(auth_client)
    # unverified: not ours yet, so allowed as a target
    ok = await shorten(auth_client, url=f"https://{HOST}/before")
    dns.txt_records[d["txt_name"]] = [d["txt_value"]]
    dns.cnames[HOST] = ["sho.rt"]
    assert (await auth_client.post(f"{DOMAINS}/{d['id']}/verify")).status_code == 200

    for url in (f"https://{HOST}/x", "http://GO.EXAMPLE.COM./x", "https://sho.rt/x"):
        r = await auth_client.post(LINKS, json={"url": url})
        assert r.status_code == 422, url
    r = await auth_client.patch(f"{LINKS}/{ok['code']}", json={"url": f"https://{HOST}/y"})
    assert r.status_code == 422
    assert (await shorten(auth_client, url="https://sub.go.example.com/"))["code"]


# --- delete -----------------------------------------------------------------------------

async def test_delete_domain_with_links(auth_client, dns):
    d = await verified_domain(auth_client, dns)
    keep = await shorten(auth_client, url="https://main.example/")
    a = await shorten(auth_client, url="https://a.example/", domain_id=d["id"])
    b = await shorten(auth_client, url="https://b.example/", domain_id=d["id"])
    await auth_client.get(f"/{a['code']}", headers=on(HOST))
    await flush(auth_client.app.state.clicks, auth_client.app.state.db.sessionmaker)
    assert (await auth_client.delete(f"{LINKS}/{b['code']}")).status_code == 204

    r = await auth_client.delete(f"{DOMAINS}/{d['id']}")
    assert r.status_code == 409 and "1 link" in r.json()["detail"]
    assert (await auth_client.get(f"/{a['code']}", headers=on(HOST))).status_code == 302

    r = await auth_client.delete(f"{DOMAINS}/{d['id']}?delete_links=true")
    assert r.status_code == 204
    assert (await auth_client.get(DOMAINS)).json()["items"] == []
    assert (await auth_client.get(f"/{a['code']}", headers=on(HOST))).status_code == 404
    assert await auth_client.app.state.cache.get(f"{HOST}:{a['code']}") is None
    listed = (await auth_client.get(LINKS)).json()
    assert [i["code"] for i in listed["items"]] == [keep["code"]]
    async with auth_client.app.state.db.sessionmaker() as s:  # hard-deleted, clicks too
        assert await s.scalar(select(func.count()).select_from(Link)) == 1
        assert await s.scalar(select(func.count()).select_from(Click)) == 0
    # pending clicks of a removed link are dropped by the flusher, not crashing it
    await flush(auth_client.app.state.clicks, auth_client.app.state.db.sessionmaker)
    # the hostname can be registered again
    assert (await auth_client.post(DOMAINS, json={"hostname": HOST})).status_code == 201


async def test_delete_domain_without_links(auth_client):
    d = await add_domain(auth_client)
    assert (await auth_client.delete(f"{DOMAINS}/{d['id']}")).status_code == 204
    assert (await auth_client.delete(f"{DOMAINS}/{d['id']}")).status_code == 404


# --- Caddy `allowed` ----------------------------------------------------------------------

async def test_allowed_endpoint(auth_client, dns):
    await verified_domain(auth_client, dns)
    await add_domain(auth_client, "pending.example.com")
    url = f"{DOMAINS}/allowed"
    for domain in ("sho.rt", HOST, "GO.EXAMPLE.COM"):
        assert (await auth_client.get(url, params={"domain": domain})).status_code == 200
    for domain in ("pending.example.com", "unknown.example", "", "a" * 300):
        r = await auth_client.get(url, params={"domain": domain})
        assert r.status_code in (404, 422), domain
    assert (await auth_client.get(url)).status_code == 404
    # public: Caddy asks without a session, from an internal hostname
    auth_client.headers.pop("Cookie")
    r = await auth_client.get(url, params={"domain": HOST}, headers=on("api:8000"))
    assert r.status_code == 200 and r.json() == {"domain": HOST, "allowed": True}


# --- what a custom host serves ----------------------------------------------------------

async def test_custom_host_serves_only_redirects(auth_client, dns):
    d = await verified_domain(auth_client, dns)
    await shorten(auth_client, url="https://docs-like.example/", alias="docs1",
                  domain_id=d["id"])
    await shorten(auth_client, url="https://apple.example/", alias="apple",
                  domain_id=d["id"])

    root = await auth_client.get("/", headers=on(HOST))
    assert root.status_code == 302 and root.headers["location"] == "http://sho.rt"
    assert (await auth_client.get("/")).status_code == 404  # primary: the SPA's job

    for path in ("/app", "/app/", "/app/links", "/api/v1/auth/me", "/api/v1/links",
                 f"{DOMAINS}/allowed?domain={HOST}", "/docs", "/redoc", "/openapi.json"):
        r = await auth_client.get(path, headers=on(HOST))
        assert r.status_code == 404, path
    r = await auth_client.post(LINKS, json={"url": "https://x.com"}, headers=on(HOST))
    assert r.status_code == 404
    # short codes that merely start like a service path still redirect
    assert (await auth_client.get("/docs1", headers=on(HOST))).status_code == 302
    assert (await auth_client.get("/apple", headers=on(HOST))).status_code == 302
    # the primary host still serves the API and docs; so does an unknown internal host
    assert (await auth_client.get("/api/v1/auth/me")).status_code == 200
    assert (await auth_client.get("/openapi.json")).status_code == 200
    assert (await auth_client.get("/healthz", headers=on(HOST))).status_code == 200


async def test_unverified_custom_host_api_blocked_too(auth_client):
    await add_domain(auth_client)
    assert (await auth_client.get("/api/v1/auth/me", headers=on(HOST))).status_code == 404


# --- primary domain reconciliation ------------------------------------------------------

async def test_primary_domain_follows_base_url(tmp_path):
    s1 = make_settings(tmp_path, "p.db")
    async with make_client(s1) as c:
        await login_as(c)
        code = (await shorten(c, url="https://a.com"))["code"]
        first_id = c.app.state.primary_domain_id
    s2 = make_settings(tmp_path, "p.db", base_url="https://new.example")
    async with make_client(s2) as c:
        assert c.app.state.primary_domain_id == first_id  # same row, renamed
        r = await c.get(f"/{code}", headers=on("new.example"))
        assert r.status_code == 302
        assert (await c.get(f"/{code}")).status_code == 404  # old host is gone
        async with c.app.state.db.sessionmaker() as s:
            assert await s.scalar(select(func.count()).select_from(Domain)) == 1


async def test_primary_host_registered_as_custom_domain_fails_startup(tmp_path):
    s1 = make_settings(tmp_path, "q.db")
    async with make_client(s1) as c:
        await login_as(c)
        await add_domain(c, "new.example")
    app_db = make_settings(tmp_path, "q.db", base_url="https://new.example")
    with pytest.raises(RuntimeError, match="custom domain"):
        async with make_client(app_db):
            pass


async def test_ensure_primary_domain_idempotent(auth_client):
    sm = auth_client.app.state.db.sessionmaker
    first = auth_client.app.state.primary_domain_id
    assert await service.ensure_primary_domain(sm, "sho.rt") == first
    assert await service.ensure_primary_domain(sm, "sho.rt") == first
