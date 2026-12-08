"""M4: PATCH (edit) and DELETE (soft delete) of links, cache invalidation, 410 tombstones."""

from datetime import UTC, datetime, timedelta

import pytest
from conftest import auth_headers, link_id, make_client, make_settings, register
from fakeredis import FakeAsyncRedis

from app.cache import TOMBSTONE
from app.models import Link

LINKS = "/api/v1/links"


def key(code: str) -> str:
    return f"sho.rt:{code}"  # cache key on the primary host


async def shorten(client, **body) -> str:
    r = await client.post(LINKS, json=body)
    assert r.status_code == 201, r.text
    return r.json()["code"]


def future(days: int = 3) -> str:
    return (datetime.now(UTC) + timedelta(days=days)).isoformat()


# --- auth / ownership --------------------------------------------------------------------

@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
async def test_owner_only(client, method):
    alice = await register(client, "alice@example.com")
    bob = await register(client, "bob@example.com")
    r = await client.post(LINKS, json={"url": "https://alice.com"}, headers=auth_headers(alice))
    code = r.json()["code"]
    body = {"json": {"url": "https://evil.com"}} if method == "PATCH" else {}

    as_bob = await client.request(method, f"{LINKS}/{code}", headers=auth_headers(bob), **body)
    assert as_bob.status_code == 404
    anon = await client.request(method, f"{LINKS}/{code}", **body)
    assert anon.status_code == 401
    no_csrf = await client.request(
        method, f"{LINKS}/{code}", headers=auth_headers(alice, csrf=False), **body
    )
    assert no_csrf.status_code == 403

    rr = await client.get(f"/{code}")  # nothing changed
    assert rr.status_code == 302 and rr.headers["location"] == "https://alice.com"


async def test_unknown_and_ownerless_404(auth_client):
    async with auth_client.app.state.db.sessionmaker() as s:
        s.add(Link(code="oldlink", url="https://old.example", clicks=0, owner_id=None,
                   domain_id=auth_client.app.state.primary_domain_id))
        await s.commit()
    for code in ("nope123", "oldlink"):
        assert (await auth_client.patch(f"{LINKS}/{code}", json={"url": "https://x.com"})) \
            .status_code == 404
        assert (await auth_client.delete(f"{LINKS}/{code}")).status_code == 404
    assert (await auth_client.get("/oldlink")).status_code == 302


# --- edit --------------------------------------------------------------------------------

async def test_edit_url_applies_to_next_redirect(auth_client):
    code = await shorten(auth_client, url="https://before.example/")
    rr = await auth_client.get(f"/{code}")  # primes the cache
    assert rr.headers["location"] == "https://before.example/"
    assert (await auth_client.app.state.cache.get(key(code)))[0] == "https://before.example/"

    r = await auth_client.patch(f"{LINKS}/{code}", json={"url": "  https://after.example/x  "})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["code"] == code and data["url"] == "https://after.example/x"
    assert data["expires_at"] is None
    # the edit wrote the new state itself (a cache miss can't put the old one back)
    assert (await auth_client.app.state.cache.get(key(code))).url == "https://after.example/x"

    rr = await auth_client.get(f"/{code}")
    assert rr.status_code == 302 and rr.headers["location"] == "https://after.example/x"
    assert (await auth_client.get(f"{LINKS}/{code}")).json()["url"] == "https://after.example/x"


async def test_edit_expiry_set_and_clear(auth_client):
    code = await shorten(auth_client, url="https://e.com", expires_in_days=1)
    await auth_client.get(f"/{code}")  # cached with the old expiry

    target = datetime.now(UTC) + timedelta(days=10)
    r = await auth_client.patch(f"{LINKS}/{code}", json={"expires_at": target.isoformat()})
    assert r.status_code == 200, r.text
    got = datetime.fromisoformat(r.json()["expires_at"])
    if got.tzinfo is None:
        got = got.replace(tzinfo=UTC)
    assert abs((got - target).total_seconds()) < 1
    assert r.json()["url"] == "https://e.com"  # omitted -> unchanged

    r = await auth_client.patch(f"{LINKS}/{code}", json={"expires_at": None})
    assert r.status_code == 200 and r.json()["expires_at"] is None
    assert (await auth_client.get(f"/{code}")).status_code == 302


async def test_edit_revives_expired_link(auth_client):
    code = await shorten(auth_client, url="https://e.com", expires_in_days=1)
    async with auth_client.app.state.db.sessionmaker() as s:
        await s.execute(
            Link.__table__.update().where(Link.code == code)
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await s.commit()
    await auth_client.app.state.cache.delete(key(code))
    assert (await auth_client.get(f"/{code}")).status_code == 410  # cached as expired
    assert (await auth_client.patch(f"{LINKS}/{code}", json={"expires_at": None})) \
        .status_code == 200
    assert (await auth_client.get(f"/{code}")).status_code == 302


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"url": None},
        {"url": ""},
        {"url": "ftp://example.com"},
        {"url": "javascript:alert(1)"},
        {"url": "https://sho.rt/abc"},  # loop back to this service
        {"url": "https://e.com/" + "a" * 2100},
        {"expires_at": "2020-01-01T00:00:00Z"},
        {"expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()},
        {"expires_at": (datetime.now(UTC) + timedelta(days=4000)).isoformat()},
        {"expires_at": "not a date"},
        {"code": "newcode"},  # the code is immutable
        {"url": "https://ok.com", "code": "newcode"},
    ],
)
async def test_edit_validation(auth_client, body):
    code = await shorten(auth_client, url="https://orig.com")
    r = await auth_client.patch(f"{LINKS}/{code}", json=body)
    assert r.status_code == 422, (body, r.text)
    info = (await auth_client.get(f"{LINKS}/{code}")).json()
    assert info["url"] == "https://orig.com" and info["code"] == code


async def test_edit_with_redis_cache(tmp_path):
    redis = FakeAsyncRedis()
    async with make_client(make_settings(tmp_path, "r.db"), redis=redis) as c:
        await c_login(c)
        code = await shorten(c, url="https://one.example")
        assert (await c.get(f"/{code}")).headers["location"] == "https://one.example"
        await c.patch(f"{LINKS}/{code}", json={"url": "https://two.example"})
        assert b'"u":"https://two.example"' in await redis.get(f"l2:sho.rt:{code}")
        assert (await c.get(f"/{code}")).headers["location"] == "https://two.example"
        assert (await c.delete(f"{LINKS}/{code}")).status_code == 204
        assert (await c.get(f"/{code}")).status_code == 410
        assert await c.app.state.cache.get(key(code)) == TOMBSTONE
        assert (await c.get(f"/{code}")).status_code == 410


async def c_login(c) -> None:
    c.headers.update(auth_headers(await register(c, "redis@example.com")))


# --- delete ------------------------------------------------------------------------------

async def test_delete_returns_410_even_when_cached(auth_client):
    code = await shorten(auth_client, url="https://gone.example")
    assert (await auth_client.get(f"/{code}")).status_code == 302  # cached
    assert await auth_client.app.state.cache.get(key(code)) is not None

    r = await auth_client.delete(f"{LINKS}/{code}")
    assert r.status_code == 204 and r.content == b""
    assert await auth_client.app.state.cache.get(key(code)) == TOMBSTONE  # written by delete

    first = await auth_client.get(f"/{code}")
    assert first.status_code == 410
    assert await auth_client.app.state.cache.get(key(code)) == TOMBSTONE
    second = await auth_client.get(f"/{code}")  # served from the tombstone
    assert second.status_code == 410

    # soft delete: the row is still there
    async with auth_client.app.state.db.sessionmaker() as s:
        row = (await s.execute(Link.__table__.select().where(Link.code == code))).first()
    assert row is not None and row.deleted_at is not None


async def test_deleted_link_not_counted(auth_client):
    code = await shorten(auth_client, url="https://gone.example")
    lid = await link_id(auth_client.app, code)
    await auth_client.delete(f"{LINKS}/{code}")
    await auth_client.get(f"/{code}")
    assert await auth_client.app.state.clicks.pending(lid) == 0


async def test_deleted_link_hidden_everywhere(auth_client):
    keep = await shorten(auth_client, url="https://keep.example")
    gone = await shorten(auth_client, url="https://gone.example")
    assert (await auth_client.delete(f"{LINKS}/{gone}")).status_code == 204

    listed = (await auth_client.get(LINKS)).json()
    assert listed["total"] == 1 and [i["code"] for i in listed["items"]] == [keep]
    for path in ("", "/stats", "/qr"):
        assert (await auth_client.get(f"{LINKS}/{gone}{path}")).status_code == 404, path
    # deleting or editing again: gone
    assert (await auth_client.delete(f"{LINKS}/{gone}")).status_code == 404
    assert (await auth_client.patch(f"{LINKS}/{gone}", json={"url": "https://x.com"})) \
        .status_code == 404


async def test_deleted_alias_stays_reserved(auth_client):
    await shorten(auth_client, url="https://first.example", alias="taken-alias")
    assert (await auth_client.delete(f"{LINKS}/taken-alias")).status_code == 204
    r = await auth_client.post(LINKS, json={"url": "https://second.example", "alias": "taken-alias"})
    assert r.status_code == 409
    assert (await auth_client.get("/taken-alias")).status_code == 410


async def test_deleted_alias_reserved_for_other_users_too(tmp_path):
    async with make_client(make_settings(tmp_path, "o.db")) as c:
        alice = await register(c, "alice@example.com")
        bob = await register(c, "bob@example.com")
        await c.post(LINKS, json={"url": "https://a.com", "alias": "shared1"},
                     headers=auth_headers(alice))
        await c.delete(f"{LINKS}/shared1", headers=auth_headers(alice))
        r = await c.post(LINKS, json={"url": "https://b.com", "alias": "shared1"},
                         headers=auth_headers(bob))
        assert r.status_code == 409
