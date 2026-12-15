"""Bug 4: sessions can be revoked ("log out everywhere"), and enabling 2FA does it too."""

import time
from datetime import UTC, datetime, timedelta

import jwt
from conftest import auth_headers, register, session_token
from test_totp import P, code_at, enrol, finish

from app import totp

REVOKE = "/api/v1/auth/sessions/revoke-all"
ME = "/api/v1/auth/me"


def old_session(client, user_id: int = 1) -> str:
    """A session cookie issued 100 seconds ago: a real one issued earlier in the test would
    share the second with the revocation, which is deliberately tolerated."""
    past = datetime.now(UTC) - timedelta(seconds=100)
    payload = {"sub": str(user_id), "iat": past, "exp": past + timedelta(days=7)}
    return jwt.encode(payload, client.app.state.ctx.settings.secret_key, algorithm="HS256")


async def test_revoke_all_logs_out_other_sessions_but_keeps_this_one(client):
    await register(client)
    a, b = old_session(client), old_session(client)
    r = await client.post(REVOKE, headers=auth_headers(a))
    assert r.status_code == 204 and r.content == b""
    fresh = session_token(r)
    assert fresh and fresh != a
    assert (await client.get(ME, headers=auth_headers(fresh))).status_code == 200
    assert (await client.get(ME, headers=auth_headers(b))).status_code == 401
    assert (await client.get(ME, headers=auth_headers(a))).status_code == 401


async def test_revoke_all_needs_a_cookie_session_and_csrf(client):
    token = await register(client)
    assert (await client.post(REVOKE)).status_code == 401
    r = await client.post(REVOKE, headers=auth_headers(token, csrf=False))
    assert r.status_code == 403
    # An API key is never a session: cookie-only route.
    created = await client.post(
        "/api/v1/keys", json={"name": "k", "scopes": ["links:write"]},
        headers=auth_headers(token),
    )
    r = await client.post(REVOKE, headers={"Authorization": f"Bearer {created.json()['key']}"})
    assert r.status_code == 401
    # None of the refusals revoked anything.
    assert (await client.get(ME, headers=auth_headers(token))).status_code == 200


async def test_enabling_2fa_logs_out_other_sessions_but_not_this_one(client):
    await register(client)
    a, b = old_session(client), old_session(client)
    setup = await client.post(f"{P}/2fa/setup", headers=auth_headers(a))
    secret = setup.json()["secret"]
    r = await client.post(
        f"{P}/2fa/enable", json={"code": code_at(secret)}, headers=auth_headers(a)
    )
    assert r.status_code == 200, r.text
    fresh = session_token(r)
    assert fresh and fresh != a
    assert (await client.get(ME, headers=auth_headers(fresh))).status_code == 200
    assert (await client.get(ME, headers=auth_headers(b))).status_code == 401


async def test_a_pending_mfa_login_from_before_a_revoke_cannot_finish(client):
    token, secret, _ = await enrol(client)
    key = totp.crypto.derive_key(client.app.state.ctx.settings.secret_key, "mfa-cookie-v1")
    past = int(time.time()) - 100
    pending = jwt.encode({"sub": "1", "iat": past, "exp": past + 250, "typ": "mfa"}, key, "HS256")
    r = await client.post(REVOKE, headers=auth_headers(token))
    assert r.status_code == 204
    done = await finish(client, pending, code_at(secret, 1))
    assert (done.status_code, done.json()["detail"]) == (401, "login expired, start again")
