"""Same-second session revocation: a per-user `session_gen` counter closes the gap that the
whole-second `iat` comparison leaves (a cookie minted in the same second as "log out
everywhere" / 2FA enable used to survive)."""

import time
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from conftest import PASSWORD, auth_headers, register, session_token
from sqlalchemy import select
from test_totp import P, code_at, enrol, finish

from app import totp
from app.models import User

REVOKE = "/api/v1/auth/sessions/revoke-all"
ME = "/api/v1/auth/me"


def mint(client, gen=None, iat=None, user_id: int = 1) -> str:
    """A session JWT with an explicit `gen` (omitted when None) and `iat` (default: now)."""
    moment = iat or datetime.now(UTC)
    payload = {"sub": str(user_id), "iat": moment, "exp": moment + timedelta(days=7)}
    if gen is not None:
        payload["gen"] = gen
    return jwt.encode(payload, client.app.state.ctx.settings.secret_key, algorithm="HS256")


def _start_of_second() -> None:
    """Sleep into the first half of a fresh second, so mint and revoke share one second."""
    frac = time.time() % 1
    if frac > 0.5:
        time.sleep(1 - frac + 0.01)


def claims(client, token: str) -> dict:
    key = client.app.state.ctx.settings.secret_key
    return jwt.decode(token, key, algorithms=["HS256"])


async def gen_of(client, user_id: int = 1) -> int:
    async with client.app.state.db.sessionmaker() as s:
        return await s.scalar(select(User.session_gen).where(User.id == user_id))


async def sessions_valid_after(client, user_id: int = 1):
    async with client.app.state.db.sessionmaker() as s:
        return await s.scalar(select(User.sessions_valid_after).where(User.id == user_id))


async def test_a_cookie_minted_in_the_same_second_as_revoke_all_is_rejected(client):
    await register(client)
    _start_of_second()
    same_second = mint(client, gen=0, iat=datetime.fromtimestamp(int(time.time()), UTC))
    assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 200
    r = await client.post(REVOKE, headers=auth_headers(mint(client, gen=0)))
    assert r.status_code == 204
    # The old iat-only rule would have let it through: its iat equals the floor.
    floor = int((await sessions_valid_after(client)).replace(tzinfo=UTC).timestamp())
    assert claims(client, same_second)["iat"] >= floor
    assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 401


async def test_a_cookie_minted_in_the_same_second_as_2fa_enable_is_rejected(client):
    await register(client)
    _start_of_second()
    same_second = mint(client, gen=0)
    setup = await client.post(f"{P}/2fa/setup", headers=auth_headers(same_second))
    secret = setup.json()["secret"]
    r = await client.post(
        f"{P}/2fa/enable", json={"code": code_at(secret)}, headers=auth_headers(same_second)
    )
    assert r.status_code == 200, r.text
    # Guard: the minted cookie really shares the revocation's second (iat-only would pass it).
    floor = int((await sessions_valid_after(client)).replace(tzinfo=UTC).timestamp())
    assert claims(client, same_second)["iat"] >= floor
    assert (await client.get(ME, headers=auth_headers(mint(client, gen=0)))).status_code == 401
    fresh = session_token(r)
    assert claims(client, fresh)["gen"] == await gen_of(client) == 1
    assert (await client.get(ME, headers=auth_headers(fresh))).status_code == 200


async def test_the_cookie_reissued_by_revoke_all_carries_the_new_gen_and_works(client):
    token = await register(client)
    assert claims(client, token)["gen"] == 0
    r = await client.post(REVOKE, headers=auth_headers(token))
    fresh = session_token(r)
    assert claims(client, fresh)["gen"] == 1
    assert (await client.get(ME, headers=auth_headers(fresh))).status_code == 200
    assert (await client.get(ME, headers=auth_headers(token))).status_code == 401


async def test_session_gen_goes_up_by_one_per_revocation(client):
    token = await register(client)
    assert await gen_of(client) == 0
    token = session_token(await client.post(REVOKE, headers=auth_headers(token)))
    assert await gen_of(client) == 1
    token = session_token(await client.post(REVOKE, headers=auth_headers(token)))
    assert await gen_of(client) == 2
    assert claims(client, token)["gen"] == 2
    assert (await client.get(ME, headers=auth_headers(token))).status_code == 200


async def test_an_old_cookie_without_gen_works_until_the_next_revocation(client):
    await register(client)
    past = datetime.now(UTC) - timedelta(seconds=100)
    old = mint(client, gen=None, iat=past)
    assert "gen" not in claims(client, old)
    assert await gen_of(client) == 0
    assert (await client.get(ME, headers=auth_headers(old))).status_code == 200
    r = await client.post(REVOKE, headers=auth_headers(old))
    assert r.status_code == 204
    assert (await client.get(ME, headers=auth_headers(old))).status_code == 401


async def test_a_cookie_with_the_wrong_gen_is_rejected(client):
    await register(client)
    assert (await client.get(ME, headers=auth_headers(mint(client, gen=5)))).status_code == 401
    assert (await client.get(ME, headers=auth_headers(mint(client, gen=-1)))).status_code == 401


@pytest.mark.parametrize("bad", ["0", True, False, 1.5, [0]])
async def test_a_non_int_gen_is_rejected_not_a_500(client, bad):
    await register(client)
    token = mint(client, gen=bad)
    assert claims(client, token)["gen"] == bad
    assert (await client.get(ME, headers=auth_headers(token))).status_code == 401


async def test_a_pending_mfa_cookie_from_the_same_second_as_a_revoke_cannot_finish(client):
    token, secret, _ = await enrol(client)
    gen = await gen_of(client)
    r = await client.post(f"{P}/login", json={"email": "user@example.com", "password": PASSWORD})
    pending = next(
        h.split("=", 1)[1].split(";", 1)[0]
        for h in r.headers.get_list("set-cookie")
        if h.startswith(f"{totp.MFA_COOKIE}=")
    )
    assert jwt.decode(
        pending, totp.crypto.derive_key(client.app.state.ctx.settings.secret_key, "mfa-cookie-v1"),
        algorithms=["HS256"],
    )["gen"] == gen
    assert (await client.post(REVOKE, headers=auth_headers(token))).status_code == 204
    done = await finish(client, pending, code_at(secret, 1))
    assert (done.status_code, done.json()["detail"]) == (401, "login expired, start again")


async def test_a_pending_mfa_cookie_without_gen_works_while_session_gen_is_zero(client):
    await register(client)
    # 2FA enabled directly in the DB so session_gen stays 0.
    from app import crypto

    secret = totp.new_secret()
    async with client.app.state.db.sessionmaker() as s:
        user = await s.get(User, 1)
        user.totp_secret_enc = crypto.encrypt_secret(client.app.state.ctx.settings.secret_key, secret)
        user.totp_enabled_at = datetime.now(UTC)
        await s.commit()
    assert await gen_of(client) == 0
    key = totp.crypto.derive_key(client.app.state.ctx.settings.secret_key, "mfa-cookie-v1")
    now = int(time.time())
    pending = jwt.encode({"sub": "1", "iat": now, "exp": now + 250, "typ": "mfa"}, key, "HS256")
    done = await finish(client, pending, code_at(secret))
    assert done.status_code == 200, done.text
    assert claims(client, session_token(done))["gen"] == 0


async def test_a_non_int_gen_in_a_pending_mfa_cookie_is_a_401_not_a_500(client):
    await register(client)
    key = totp.crypto.derive_key(client.app.state.ctx.settings.secret_key, "mfa-cookie-v1")
    now = int(time.time())
    for bad in ("0", True, 1.5):
        pending = jwt.encode(
            {"sub": "1", "iat": now, "exp": now + 250, "typ": "mfa", "gen": bad}, key, "HS256"
        )
        done = await finish(client, pending, "123456")
        assert (done.status_code, done.json()["detail"]) == (401, "login expired, start again")


async def test_a_password_change_bumps_session_gen_and_reissues_the_cookie(client):
    token = await register(client)
    r = await client.post(
        f"{P}/change-password",
        json={"current_password": PASSWORD, "new_password": "another-Password-1"},
        headers=auth_headers(token),
    )
    assert r.status_code == 200, r.text
    assert await gen_of(client) == 1
    fresh = session_token(r)
    assert claims(client, fresh)["gen"] == 1
    assert (await client.get(ME, headers=auth_headers(fresh))).status_code == 200


async def test_login_and_register_cookies_carry_the_current_gen(client):
    token = await register(client)
    token = session_token(await client.post(REVOKE, headers=auth_headers(token)))
    r = await client.post(f"{P}/login", json={"email": "user@example.com", "password": PASSWORD})
    assert claims(client, session_token(r))["gen"] == 1
