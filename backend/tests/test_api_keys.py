"""API key lifecycle: /api/v1/keys is cookie-only CRUD; the full key is shown exactly once."""

import re

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import verification
from app.models import ApiKey
from tests.conftest import auth_headers, make_client, make_settings, register

KEY_RE = re.compile(r"^shrt_[0-9a-f]{8}_[A-Za-z0-9_-]{43}$")
BODY = {"name": "ci", "scopes": ["links:read"], "expires_in_days": None}


async def new_user(client, email="user@example.com"):
    return auth_headers(await register(client, email))


async def make_key(client, h, **over):
    r = await client.post("/api/v1/keys", json={**BODY, **over}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


async def test_create_returns_the_key_once_and_list_never_does(client):
    h = await new_user(client)
    created = await make_key(client, h, name="  laptop ", scopes=["stats:read", "links:read"])
    assert KEY_RE.match(created["key"])
    assert created["prefix"] == created["key"].split("_")[1]
    assert created["name"] == "laptop"
    assert created["scopes"] == ["links:read", "stats:read"]  # sorted, stored deterministically
    assert created["expires_at"] is None and created["revoked_at"] is None

    listed = (await client.get("/api/v1/keys", headers=h)).json()
    assert [k["id"] for k in listed] == [created["id"]]
    assert "key" not in listed[0] and "key_hash" not in listed[0]
    assert created["key"] not in str(listed)


async def test_only_the_hash_is_stored(client):
    h = await new_user(client)
    created = await make_key(client, h)
    async with client.app.state.db.sessionmaker() as s:
        row = await s.scalar(select(ApiKey))
    assert len(row.key_hash) == 64 and row.key_hash != created["key"]
    assert created["key"] not in (row.name, row.prefix, row.key_hash, row.scopes)


async def test_expiry_is_computed_from_days(client):
    h = await new_user(client)
    k = await make_key(client, h, expires_in_days=30)
    assert k["expires_at"] is not None
    assert k["expires_at"] > k["created_at"]


@pytest.mark.parametrize("over", [
    {"scopes": ["admin"]},
    {"scopes": []},
    {"name": ""},
    {"name": "   "},
    {"name": "x" * 101},
    {"expires_in_days": 0},
    {"expires_in_days": 366},
])
async def test_create_validation(client, over):
    h = await new_user(client)
    r = await client.post("/api/v1/keys", json={**BODY, **over}, headers=h)
    assert r.status_code == 422


async def test_keys_endpoints_need_a_session_and_csrf(client):
    assert (await client.get("/api/v1/keys")).status_code == 401
    assert (await client.post("/api/v1/keys", json=BODY)).status_code == 401
    token = await register(client)
    no_csrf = auth_headers(token, csrf=False)
    assert (await client.post("/api/v1/keys", json=BODY, headers=no_csrf)).status_code == 403
    assert (await client.delete("/api/v1/keys/1", headers=no_csrf)).status_code == 403
    assert (await client.get("/api/v1/keys", headers=no_csrf)).status_code == 200  # GET is safe


async def test_limit_of_25_active_keys_and_revoked_do_not_count(client):
    h = await new_user(client)
    ids = [(await make_key(client, h, name=f"k{i}"))["id"] for i in range(25)]
    r = await client.post("/api/v1/keys", json=BODY, headers=h)
    assert r.status_code == 409 and "too many API keys" in r.json()["detail"]
    assert (await client.delete(f"/api/v1/keys/{ids[0]}", headers=h)).status_code == 204
    await make_key(client, h, name="after-revoke")  # a slot opened up


async def test_limit_is_per_user(client):
    h1 = await new_user(client, "a@example.com")
    for i in range(25):
        await make_key(client, h1, name=f"k{i}")
    h2 = await new_user(client, "b@example.com")
    await make_key(client, h2)


async def test_revoke_is_idempotent_and_listed_newest_first(client):
    h = await new_user(client)
    first = await make_key(client, h, name="first")
    second = await make_key(client, h, name="second")
    assert (await client.delete(f"/api/v1/keys/{first['id']}", headers=h)).status_code == 204
    after = (await client.get("/api/v1/keys", headers=h)).json()
    revoked_at = {k["id"]: k["revoked_at"] for k in after}[first["id"]]
    assert revoked_at is not None
    assert (await client.delete(f"/api/v1/keys/{first['id']}", headers=h)).status_code == 204
    listed = (await client.get("/api/v1/keys", headers=h)).json()
    assert [k["id"] for k in listed] == [second["id"], first["id"]]  # newest first, revoked kept
    assert {k["id"]: k["revoked_at"] for k in listed}[first["id"]] == revoked_at  # unchanged
    assert listed[0]["revoked_at"] is None


async def test_other_users_keys_are_invisible(client):
    h1 = await new_user(client, "a@example.com")
    h2 = await new_user(client, "b@example.com")
    k = await make_key(client, h1)
    assert (await client.get("/api/v1/keys", headers=h2)).json() == []
    assert (await client.delete(f"/api/v1/keys/{k['id']}", headers=h2)).status_code == 404
    assert (await client.delete("/api/v1/keys/9999", headers=h2)).status_code == 404
    still = (await client.get("/api/v1/keys", headers=h1)).json()
    assert still[0]["revoked_at"] is None


async def test_create_has_a_per_user_rate_budget(tmp_path):
    async with make_client(make_settings(tmp_path, rate_limit_per_minute=2)) as c:
        h = await new_user(c)
        await make_key(c, h)
        await make_key(c, h)
        assert (await c.post("/api/v1/keys", json=BODY, headers=h)).status_code == 429


async def test_unverified_user_cannot_create_keys_when_verification_is_required(
    strict_client, monkeypatch
):
    """Wiring test for `RequireVerifiedUser`. Agent A implements `ensure_verified`; this
    stands in for it with the documented contract, so the test checks MY wiring (create is
    gated, list is not) and keeps passing with the real policy."""

    def fake(ctx, principal):
        if ctx.verification_required and principal.user.email_verified_at is None:
            raise HTTPException(403, "verify your email address to create API keys")

    monkeypatch.setattr(verification, "ensure_verified", fake)
    h = await new_user(strict_client)
    r = await strict_client.post("/api/v1/keys", json=BODY, headers=h)
    assert r.status_code == 403 and "verify your email" in r.json()["detail"]
    assert (await strict_client.get("/api/v1/keys", headers=h)).status_code == 200
