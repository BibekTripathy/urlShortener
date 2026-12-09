"""Authorization: Bearer shrt_<prefix>_<secret> on the link endpoints."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select, update

from app import access
from app.models import ApiKey, User, utcnow
from tests.conftest import auth_headers, make_client, make_settings, register

ALL = ["links:read", "links:write", "stats:read"]
# (method, path template, body, scope) for every link endpoint.
ENDPOINTS = [
    ("GET", "/api/v1/links", None, "links:read"),
    ("GET", "/api/v1/links/export.csv", None, "links:read"),
    ("GET", "/api/v1/links/{c}", None, "links:read"),
    ("GET", "/api/v1/links/{c}/qr", None, "links:read"),
    ("POST", "/api/v1/links", {"url": "https://example.com/new"}, "links:write"),
    ("POST", "/api/v1/links/bulk", {"items": [{"url": "https://example.com/b"}]}, "links:write"),
    ("PATCH", "/api/v1/links/{c}", {"max_clicks": 5}, "links:write"),
    ("DELETE", "/api/v1/links/{c}", None, "links:write"),
    ("GET", "/api/v1/links/{c}/stats", None, "stats:read"),
]


async def setup(client, scopes=ALL, email="user@example.com", alias="abc1234", **over):
    """A user with one link (code 'abc1234') and a key; returns (cookie headers, key dict)."""
    h = auth_headers(await register(client, email))
    r = await client.post(
        "/api/v1/links", json={"url": "https://example.com/x", "alias": alias}, headers=h
    )
    assert r.status_code == 201, r.text
    r = await client.post("/api/v1/keys", json={"name": "k", "scopes": scopes, **over}, headers=h)
    assert r.status_code == 201, r.text
    return h, r.json()


def bearer(key: dict | str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key if isinstance(key, str) else key['key']}"}


async def request(client, method, path, body, headers):
    return await client.request(method, path.format(c="abc1234"), json=body, headers=headers)


async def post_link(client, headers, n=1):
    return await client.post(
        "/api/v1/links", json={"url": f"https://example.com/p{n}"}, headers=headers
    )


async def test_bearer_works_without_csrf_header_and_without_cookie(client):
    _, key = await setup(client)
    assert (await post_link(client, bearer(key))).status_code == 201
    assert (await client.get("/api/v1/links", headers=bearer(key))).json()["total"] == 2


async def test_cookie_still_needs_csrf(client):
    h, _ = await setup(client)
    assert (await post_link(client, {"Cookie": h["Cookie"]})).status_code == 403


@pytest.mark.parametrize("method,path,body,scope", ENDPOINTS)
async def test_scope_gates_every_endpoint(client, method, path, body, scope):
    _, full = await setup(client)
    _, wrong = await setup(
        client, scopes=[s for s in ALL if s != scope], email="b@example.com", alias="other12"
    )
    r = await request(client, method, path, body, bearer(wrong))
    # b's key has other scopes: scope check runs before the (other owner's) link lookup
    assert r.status_code == 403 and scope in r.json()["detail"]
    r = await request(client, method, path, body, bearer(full))
    assert r.status_code < 300, (r.status_code, r.text)


async def test_unknown_malformed_and_foreign_tokens_are_401(client):
    h, key = await setup(client)
    for bad in ("shrt_deadbeef_" + "x" * 43, "garbage", "shrt_", "shrt_zz_x", key["key"] + "x"):
        r = await client.get("/api/v1/links", headers=bearer(bad))
        assert r.status_code == 401, bad
        assert r.headers["www-authenticate"] == "Bearer"
    token = h["Cookie"].split("=", 1)[1]  # a session JWT is not an API key
    assert (await client.get("/api/v1/links", headers=bearer(token))).status_code == 401


async def test_revoked_key_is_401_on_the_next_request(client):
    h, key = await setup(client)
    assert (await client.get("/api/v1/links", headers=bearer(key))).status_code == 200
    assert (await client.delete(f"/api/v1/keys/{key['id']}", headers=h)).status_code == 204
    r = await client.get("/api/v1/links", headers=bearer(key))
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


async def test_expired_key_is_401(client):
    _, key = await setup(client, expires_in_days=1)
    async with client.app.state.db.sessionmaker() as s:
        await s.execute(update(ApiKey).values(expires_at=utcnow() - timedelta(seconds=1)))
        await s.commit()
    r = await client.get("/api/v1/links", headers=bearer(key))
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


async def test_cookie_and_bearer_together_is_400(client):
    h, key = await setup(client)
    r = await client.get("/api/v1/links", headers={**h, **bearer(key)})
    assert r.status_code == 400 and "not both" in r.json()["detail"]
    # even with a garbage key: the ambiguity is the error, checked first
    assert (await client.get("/api/v1/links", headers={**h, **bearer("nope")})).status_code == 400


async def test_other_authorization_schemes_are_ignored(client):
    h, _ = await setup(client)
    basic = {"Authorization": "Basic dTpw"}
    assert (await client.get("/api/v1/links", headers={**h, **basic})).status_code == 200
    assert (await client.get("/api/v1/links", headers=basic)).status_code == 401


async def test_key_only_sees_its_owners_links(client):
    await setup(client)
    _, other = await setup(client, email="b@example.com", alias="other12")
    assert (await client.get("/api/v1/links/abc1234", headers=bearer(other))).status_code == 404
    mine = (await client.get("/api/v1/links", headers=bearer(other))).json()
    assert [i["code"] for i in mine["items"]] == ["other12"]


async def test_keys_cannot_reach_any_non_link_route(client):
    """Keys stay link-only: every other API route is cookie-only, so a (maximally scoped)
    valid key gets 401 there. Iterates the OpenAPI schema, so a new route is covered
    automatically (and fails here if its author used the wrong dependency)."""
    _, key = await setup(client)
    ops = [
        (method.upper(), path)
        for path, item in client.app.openapi()["paths"].items()
        if path.startswith("/api/") and not path.startswith("/api/v1/links")
        for method in item
        if method in {"get", "post", "put", "patch", "delete"}
    ]
    for prefix in ("/api/v1/keys", "/api/v1/domains", "/api/v1/auth"):
        assert any(p.startswith(prefix) for _, p in ops), prefix
    checked = 0
    for method, path in ops:
        p = path
        for ident in ("key_id", "domain_id", "report_id", "user_id", "id", "token", "code"):
            p = p.replace("{" + ident + "}", "1")
        # Public endpoints (register, login, reports, ...) don't answer 401 to an anonymous
        # caller either; only credential-gated routes are in scope here.
        if (await client.request(method, p, json={})).status_code != 401:
            continue
        r = await client.request(method, p, json={}, headers=bearer(key))
        assert r.status_code == 401, (method, path, r.status_code)
        checked += 1
    assert checked >= 4  # at least /keys (3) and /domains


async def test_user_budget_and_key_budget_are_separate(tmp_path):
    async with make_client(make_settings(tmp_path, rate_limit_per_minute=2)) as c:
        h, k1 = await setup(c)  # link create (cookie) + key create used 2 of the user's 2
        r = await c.post("/api/v1/keys", json={"name": "k2", "scopes": ALL}, headers=h)
        assert r.status_code == 429  # the user budget is spent...
        for n in range(2):  # ...but the key has its own
            assert (await post_link(c, bearer(k1), n)).status_code == 201
        assert (await post_link(c, bearer(k1), 9)).status_code == 429


async def test_two_keys_of_one_user_have_separate_budgets(tmp_path):
    async with make_client(make_settings(tmp_path, rate_limit_per_minute=3)) as c:
        h, k1 = await setup(c)
        r = await c.post("/api/v1/keys", json={"name": "k2", "scopes": ALL}, headers=h)
        k2 = r.json()
        for n in range(3):
            assert (await post_link(c, bearer(k1), n)).status_code == 201
        assert (await post_link(c, bearer(k1), 9)).status_code == 429
        assert (await post_link(c, bearer(k2), 9)).status_code == 201


async def test_last_used_at_is_written_at_most_once_a_minute(client, monkeypatch):
    _, key = await setup(client)
    now = utcnow()
    monkeypatch.setattr(access, "utcnow", lambda: now)
    updates: list[str] = []

    @event.listens_for(client.app.state.db.engine.sync_engine, "before_cursor_execute")
    def count(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("UPDATE API_KEYS"):
            updates.append(statement)

    async def last_used():
        async with client.app.state.db.sessionmaker() as s:
            return await s.scalar(select(ApiKey.last_used_at))

    assert await last_used() is None
    for _ in range(5):
        assert (await client.get("/api/v1/links", headers=bearer(key))).status_code == 200
    assert len(updates) == 1
    first = await last_used()
    assert first is not None

    monkeypatch.setattr(access, "utcnow", lambda: now + timedelta(seconds=30))
    await client.get("/api/v1/links", headers=bearer(key))
    assert len(updates) == 1  # still inside the minute

    monkeypatch.setattr(access, "utcnow", lambda: now + timedelta(seconds=61))
    await client.get("/api/v1/links", headers=bearer(key))
    assert len(updates) == 2
    assert (await last_used()) > first


async def test_failed_auth_does_not_touch_last_used(client):
    _, key = await setup(client, scopes=["links:read"])
    assert (await post_link(client, bearer(key))).status_code == 403
    async with client.app.state.db.sessionmaker() as s:
        assert await s.scalar(select(ApiKey.last_used_at)) is None


async def test_openapi_bearer_scheme_only_on_link_routes(client):
    spec = client.app.openapi()
    scheme = spec["components"]["securitySchemes"]["ApiKey"]
    assert scheme["type"] == "http" and scheme["scheme"] == "bearer"
    for path, item in spec["paths"].items():
        for method, op in item.items():
            secured = any("ApiKey" in req for req in op.get("security", []))
            assert secured == path.startswith("/api/v1/links"), (method, path)


async def test_qr_vary_includes_authorization(client):
    _, key = await setup(client)
    r = await client.get("/api/v1/links/abc1234/qr", headers=bearer(key))
    assert r.status_code == 200
    assert "authorization" in r.headers["vary"].lower()


async def test_unverified_owner_cannot_create_links_with_a_key(strict_client):
    """`verified=True` routes check the key's OWNER too, using the real policy (no fake).

    Creating a key is itself a verified route, so the owner is verified first; then the
    verification is withdrawn, and the key must be refused on the next link create."""
    h = auth_headers(await register(strict_client))
    await set_verified(strict_client, datetime.now(UTC))
    r = await strict_client.post("/api/v1/keys", json={"name": "k", "scopes": ALL}, headers=h)
    assert r.status_code == 201
    await set_verified(strict_client, None)
    r = await post_link(strict_client, bearer(r.json()))
    assert r.status_code == 403 and "verify your email" in r.json()["detail"]


async def set_verified(client, when):
    """Write `users.email_verified_at` directly (the only user in these tests has id 1)."""
    async with client.app.state.db.sessionmaker() as s:
        await s.execute(update(User).where(User.id == 1).values(email_verified_at=when))
        await s.commit()
