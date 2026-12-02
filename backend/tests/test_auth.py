"""Accounts: register/login/logout/me, session cookie, CSRF, owner-scoped links."""

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from conftest import (
    PASSWORD,
    auth_headers,
    login_as,
    make_client,
    make_settings,
    register,
    session_token,
)
from httpx import ASGITransport, AsyncClient

from app import auth
from app.models import Link, User

REGISTER, LOGIN = "/api/v1/auth/register", "/api/v1/auth/login"
LOGOUT, ME = "/api/v1/auth/logout", "/api/v1/auth/me"
SECRET = "test-secret-key-that-is-long-enough-for-hs256"


def creds(email="user@example.com", password=PASSWORD):
    return {"email": email, "password": password}


# --- register ---------------------------------------------------------------------------


async def test_register_ok_sets_cookie_and_normalizes_email(client):
    r = await client.post(REGISTER, json=creds("  New.User@Example.COM "))
    assert r.status_code == 201
    body = r.json()
    assert body["email"] == "new.user@example.com"
    assert set(body) == {"id", "email", "created_at"}  # never the hash
    token = session_token(r)
    assert auth.decode_token(token, SECRET) == body["id"]
    async with client.app.state.db.sessionmaker() as s:
        user = await s.get(User, body["id"])
    assert user.password_hash.startswith("$argon2") and PASSWORD not in user.password_hash


async def test_register_duplicate_email_409(client):
    await register(client, "dup@example.com")
    r = await client.post(REGISTER, json=creds("DUP@example.com"))  # case-insensitive
    assert r.status_code == 409


@pytest.mark.parametrize("password", ["", "short", "1234567", "x" * 129])
async def test_register_weak_or_long_password_422(client, password):
    assert (await client.post(REGISTER, json=creds(password=password))).status_code == 422


async def test_register_password_bounds_ok(client):
    assert (await client.post(REGISTER, json=creds("a@example.com", "x" * 8))).status_code == 201
    assert (await client.post(REGISTER, json=creds("b@example.com", "x" * 128))).status_code == 201


@pytest.mark.parametrize("email", ["", "not-an-email", "a@", "@example.com", "a b@example.com"])
async def test_register_bad_email_422(client, email):
    assert (await client.post(REGISTER, json=creds(email))).status_code == 422


# --- login ------------------------------------------------------------------------------


async def test_login_ok(client):
    await register(client)
    r = await client.post(LOGIN, json=creds("USER@example.com"))
    assert r.status_code == 200 and r.json()["email"] == "user@example.com"
    token = session_token(r)
    assert (await client.get(ME, headers=auth_headers(token))).status_code == 200


async def test_login_wrong_password_and_unknown_email_identical_401(client, monkeypatch):
    await register(client)
    dummy_calls = []
    real = auth.verify_dummy

    async def spy(password):
        dummy_calls.append(password)
        await real(password)

    monkeypatch.setattr(auth, "verify_dummy", spy)
    wrong = await client.post(LOGIN, json=creds(password="wrong-password"))
    unknown = await client.post(LOGIN, json=creds("nobody@example.com"))
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"detail": "invalid email or password"}
    assert session_token(wrong) is None and session_token(unknown) is None
    assert dummy_calls == [PASSWORD]  # unknown email still paid for a hash verify


async def test_login_rate_limited_per_ip_and_per_email(tmp_path):
    async with make_client(make_settings(tmp_path, login_rate_limit_per_minute=3)) as c:
        bad = creds("victim@example.com", "wrong-password")
        codes = [(await c.post(LOGIN, json=bad)).status_code for _ in range(4)]
        assert codes == [401, 401, 401, 429]
        # this IP is now exhausted for any email
        assert (await c.post(LOGIN, json=creds("other@example.com"))).status_code == 429

    # per email: attempts from many IPs against one account are limited too
    async with make_client(make_settings(tmp_path, "b.db", login_rate_limit_per_minute=2)) as c:
        app = c.app
        codes = []
        for i in range(3):
            # fresh client address per request, same target email
            t = ASGITransport(app=app, client=(f"10.0.0.{i}", 1234))
            async with AsyncClient(transport=t, base_url="http://test") as other:
                codes.append((await other.post(LOGIN, json=bad)).status_code)
        assert codes == [401, 401, 429]


async def test_register_rate_limited(tmp_path):
    async with make_client(make_settings(tmp_path, login_rate_limit_per_minute=2)) as c:
        codes = [
            (await c.post(REGISTER, json=creds(f"u{i}@example.com"))).status_code
            for i in range(3)
        ]
    assert codes == [201, 201, 429]


# --- cookie / session -------------------------------------------------------------------


async def test_cookie_attributes(client):
    r = await client.post(REGISTER, json=creds())
    header = next(h for h in r.headers.get_list("set-cookie") if h.startswith("shrt_session="))
    attrs = {a.strip().lower() for a in header.split(";")[1:]}
    assert "httponly" in attrs
    assert "samesite=lax" in attrs
    assert "path=/" in attrs
    assert "secure" in attrs  # COOKIE_SECURE defaults to true
    assert f"max-age={7 * 86400}" in attrs


async def test_cookie_not_secure_when_disabled(tmp_path):
    async with make_client(make_settings(tmp_path, cookie_secure=False)) as c:
        r = await c.post(REGISTER, json=creds())
    header = next(h for h in r.headers.get_list("set-cookie") if h.startswith("shrt_session="))
    assert "secure" not in {a.strip().lower() for a in header.split(";")[1:]}


async def test_me(client):
    assert (await client.get(ME)).status_code == 401
    token = await register(client)
    r = await client.get(ME, headers=auth_headers(token, csrf=False))  # GET: no CSRF needed
    assert r.status_code == 200 and r.json()["email"] == "user@example.com"


async def test_logout_clears_cookie(client):
    token = await register(client)
    r = await client.post(LOGOUT, headers=auth_headers(token))
    assert r.status_code == 204
    header = next(h for h in r.headers.get_list("set-cookie") if h.startswith("shrt_session="))
    attrs = {a.strip().lower() for a in header.split(";")[1:]}
    assert "max-age=0" in attrs and "path=/" in attrs and "httponly" in attrs
    assert session_token(r) in ("", '""')
    # without a cookie, logout is a harmless no-op
    assert (await client.post(LOGOUT)).status_code == 204


async def test_logout_requires_csrf_header_when_cookie_sent(client):
    token = await register(client)
    assert (await client.post(LOGOUT, headers=auth_headers(token, csrf=False))).status_code == 403


def _token(sub, exp_delta, secret=SECRET):
    payload = {"sub": str(sub), "exp": datetime.now(UTC) + exp_delta}
    return jwt.encode(payload, secret, algorithm="HS256")


async def test_valid_expired_and_tampered_tokens(client):
    uid = (await client.post(REGISTER, json=creds())).json()["id"]
    client.cookies.clear()
    # sanity check: a hand-made valid token works, so the failures below are meaningful
    good = _token(uid, timedelta(hours=1))
    assert (await client.get(ME, headers=auth_headers(good))).status_code == 200

    expired = _token(uid, timedelta(seconds=-10))
    wrong_key = _token(uid, timedelta(hours=1), secret="another-secret-entirely-and-long-enough")
    head, payload, sig = good.split(".")
    tampered = f"{head}.{payload}.{sig[:-2]}{'AA' if sig[-2:] != 'AA' else 'BB'}"
    no_exp = jwt.encode({"sub": str(uid)}, SECRET, algorithm="HS256")
    unknown_user = _token(uid + 999, timedelta(hours=1))
    none_alg = jwt.encode({"sub": str(uid), "exp": 9999999999}, None, algorithm="none")
    for bad in [expired, wrong_key, tampered, no_exp, unknown_user, none_alg, "garbage"]:
        r = await client.get(ME, headers=auth_headers(bad))
        assert r.status_code == 401, bad


# --- links ------------------------------------------------------------------------------


async def test_anonymous_create_401(client):
    r = await client.post("/api/v1/links", json={"url": "https://example.com"})
    assert r.status_code == 401


async def test_create_without_csrf_header_403(client):
    token = await register(client)
    r = await client.post("/api/v1/links", json={"url": "https://example.com"},
                          headers=auth_headers(token, csrf=False))
    assert r.status_code == 403
    r = await client.post("/api/v1/links", json={"url": "https://example.com"},
                          headers={**auth_headers(token, csrf=False), "X-Requested-With": "x"})
    assert r.status_code == 403
    # sanity: same token with the header succeeds
    r = await client.post("/api/v1/links", json={"url": "https://example.com"},
                          headers=auth_headers(token))
    assert r.status_code == 201


async def test_create_sets_owner_id(auth_client):
    me = (await auth_client.get(ME)).json()
    code = (await auth_client.post("/api/v1/links", json={"url": "https://e.com"})).json()["code"]
    async with auth_client.app.state.db.sessionmaker() as s:
        link = (await s.execute(Link.__table__.select().where(Link.code == code))).first()
    assert link.owner_id == me["id"]


async def test_other_users_link_404_but_redirect_public(client):
    alice = await register(client, "alice@example.com")
    bob = await register(client, "bob@example.com")
    r = await client.post("/api/v1/links", json={"url": "https://alice.com"},
                          headers=auth_headers(alice))
    code = r.json()["code"]
    assert (await client.get(f"/api/v1/links/{code}", headers=auth_headers(alice))).status_code \
        == 200
    assert (await client.get(f"/api/v1/links/{code}", headers=auth_headers(bob))).status_code \
        == 404
    assert (await client.get(f"/api/v1/links/{code}")).status_code == 401  # anonymous
    # the redirect itself stays public
    rr = await client.get(f"/{code}")
    assert rr.status_code == 302 and rr.headers["location"] == "https://alice.com"


async def test_ownerless_v01_link_404_but_redirects(auth_client):
    async with auth_client.app.state.db.sessionmaker() as s:
        s.add(Link(code="oldlink", url="https://old.example", clicks=0, owner_id=None,
                   domain_id=auth_client.app.state.primary_domain_id))
        await s.commit()
    assert (await auth_client.get("/api/v1/links/oldlink")).status_code == 404
    assert (await auth_client.get("/oldlink")).status_code == 302
    listed = (await auth_client.get("/api/v1/links")).json()
    assert listed == {"items": [], "total": 0}


async def test_list_own_links_paginated_newest_first(client):
    alice = auth_headers(await register(client, "alice@example.com"))
    bob = auth_headers(await register(client, "bob@example.com"))
    for i in range(5):
        r = await client.post("/api/v1/links", json={"url": f"https://a.com/{i}"}, headers=alice)
        assert r.status_code == 201
    await client.post("/api/v1/links", json={"url": "https://b.com"}, headers=bob)

    r = await client.get("/api/v1/links", params={"limit": 2, "offset": 0}, headers=alice)
    assert r.status_code == 200
    page = r.json()
    assert page["total"] == 5
    assert [i["url"] for i in page["items"]] == ["https://a.com/4", "https://a.com/3"]
    page3 = (await client.get("/api/v1/links", params={"limit": 2, "offset": 4},
                              headers=alice)).json()
    assert [i["url"] for i in page3["items"]] == ["https://a.com/0"] and page3["total"] == 5
    default = (await client.get("/api/v1/links", headers=alice)).json()
    assert len(default["items"]) == 5  # default limit 20
    bobs = (await client.get("/api/v1/links", headers=bob)).json()
    assert bobs["total"] == 1 and bobs["items"][0]["url"] == "https://b.com"


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"offset": -1}])
async def test_list_bad_pagination_422(auth_client, params):
    assert (await auth_client.get("/api/v1/links", params=params)).status_code == 422


async def test_list_max_limit_100_ok(auth_client):
    assert (await auth_client.get("/api/v1/links", params={"limit": 100})).status_code == 200


async def test_list_requires_login(client):
    assert (await client.get("/api/v1/links")).status_code == 401


async def test_list_includes_pending_clicks(auth_client):
    code = (await auth_client.post("/api/v1/links", json={"url": "https://e.com"})).json()["code"]
    await auth_client.get(f"/{code}")
    items = (await auth_client.get("/api/v1/links")).json()["items"]
    assert items[0]["clicks"] == 1


# --- CORS / config ----------------------------------------------------------------------


async def test_cors_credentials_and_headers(client):
    r = await client.options("/api/v1/links", headers={
        "Origin": "http://localhost:5173",
        "Access-Control-Request-Method": "PATCH",
        "Access-Control-Request-Headers": "content-type,x-requested-with",
    })
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert r.headers["access-control-allow-credentials"] == "true"
    methods = {m.strip() for m in r.headers["access-control-allow-methods"].split(",")}
    assert {"GET", "POST", "PATCH", "DELETE"} <= methods
    allowed = r.headers["access-control-allow-headers"].lower()
    assert "x-requested-with" in allowed and "content-type" in allowed


async def test_cors_unknown_origin_rejected(client):
    r = await client.options("/api/v1/links", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in r.headers


def test_wildcard_cors_origin_rejected(tmp_path):
    with pytest.raises(ValueError):
        make_settings(tmp_path, cors_origins=["*"])


def test_missing_secret_key_generates_random_with_warning(tmp_path, caplog):
    with caplog.at_level("WARNING"):
        a = make_settings(tmp_path, secret_key="")
        b = make_settings(tmp_path, secret_key="")
    assert len(a.secret_key) >= 32 and a.secret_key != b.secret_key
    assert "SECRET_KEY" in caplog.text


async def test_password_hashing_roundtrip():
    h = await auth.hash_password("s3cret-password")
    assert await auth.verify_password(h, "s3cret-password")
    assert not await auth.verify_password(h, "wrong")
    assert not await auth.verify_password("not-a-hash", "s3cret-password")


def test_normalize_email():
    assert auth.normalize_email("  Foo@Example.COM ") == "foo@example.com"


async def test_login_as_helper_switches_user(auth_client):
    await login_as(auth_client, "second@example.com")
    assert (await auth_client.get(ME)).json()["email"] == "second@example.com"
