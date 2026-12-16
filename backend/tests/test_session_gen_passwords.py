"""Same-second session revocation for password change and password reset: both bump
`users.session_gen` in the same UPDATE that stamps `password_changed_at`, so a cookie minted
in the same second as the change no longer survives it."""

import time
from datetime import UTC, datetime

import jwt
from conftest import PASSWORD, auth_headers, register, session_token
from sqlalchemy import select
from test_password_reset import CHANGE, FORGOT, ME, NEW, RESET
from test_session_gen import _start_of_second, claims, gen_of, mint
from test_totp import P, code_at, enrol, finish, mfa_cookie, password_step

from app import totp
from app.models import User


async def changed_floor(client) -> int:
    async with client.app.state.db.sessionmaker() as s:
        at = await s.scalar(select(User.password_changed_at).where(User.id == 1))
    return int(at.replace(tzinfo=UTC).timestamp())


async def _change(client, token):
    return await client.post(
        CHANGE, json={"current_password": PASSWORD, "new_password": NEW},
        headers=auth_headers(token),
    )


async def _reset(client, mail):
    await client.post(FORGOT, json={"email": "user@example.com"})
    return await client.post(RESET, json={"token": mail.token("reset"), "password": NEW})


async def test_a_cookie_minted_in_the_same_second_as_a_password_change_is_rejected(client):
    token = await register(client)
    _start_of_second()
    same_second = mint(client, gen=0, iat=datetime.fromtimestamp(int(time.time()), UTC))
    assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 200
    r = await _change(client, token)
    assert r.status_code == 200, r.text
    # Guard: the minted cookie really shares the change's second.
    assert claims(client, same_second)["iat"] >= await changed_floor(client)
    assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 401
    assert (await client.get(ME, headers=auth_headers(token))).status_code == 401


async def test_the_cookie_reissued_by_change_password_carries_the_new_gen_and_works(client):
    token = await register(client)
    r = await _change(client, token)
    fresh = session_token(r)
    assert claims(client, fresh)["gen"] == await gen_of(client) == 1
    assert (await client.get(ME, headers=auth_headers(fresh))).status_code == 200


async def test_a_password_change_and_a_reset_each_bump_session_gen_by_one(strict_client, mail):
    client = strict_client
    token = await register(client)
    assert await gen_of(client) == 0
    assert (await _change(client, token)).status_code == 200
    assert await gen_of(client) == 1
    assert (await _reset(client, mail)).status_code == 204
    assert await gen_of(client) == 2


async def test_a_cookie_minted_in_the_same_second_as_a_password_reset_is_rejected(
    strict_client, mail
):
    client = strict_client
    await register(client)
    _start_of_second()
    same_second = mint(client, gen=0, iat=datetime.fromtimestamp(int(time.time()), UTC))
    assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 200
    r = await _reset(client, mail)
    assert r.status_code == 204
    assert session_token(r) is None  # still no cookie from a reset
    assert claims(client, same_second)["iat"] >= await changed_floor(client)
    assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 401
    ok = await client.post("/api/v1/auth/login", json={"email": "user@example.com", "password": NEW})
    assert claims(client, session_token(ok))["gen"] == 1
    assert (await client.get(ME, headers=auth_headers(session_token(ok)))).status_code == 200


async def test_reset_keeps_the_verified_stamp_and_the_new_hash_alongside_the_bump(
    strict_client, mail
):
    client = strict_client
    await register(client)
    assert (await _reset(client, mail)).status_code == 204
    async with client.app.state.db.sessionmaker() as s:
        user = await s.get(User, 1)
        assert user.email_verified_at is not None and user.session_gen == 1
        assert user.password_changed_at is not None


async def test_a_pending_mfa_cookie_from_before_a_reset_is_rejected_even_in_the_same_second(
    strict_client, mail
):
    client = strict_client
    _, secret, _ = await enrol(client)
    _start_of_second()
    pending = mfa_cookie(await password_step(client))
    key = totp.crypto.derive_key(client.app.state.ctx.settings.secret_key, "mfa-cookie-v1")
    iat = jwt.decode(pending, key, algorithms=["HS256"])["iat"]
    assert (await _reset(client, mail)).status_code == 204
    assert iat >= await changed_floor(client)  # same second: only the gen can catch it
    done = await finish(client, pending, code_at(secret, 1))
    assert (done.status_code, done.json()["detail"]) == (401, "login expired, start again")
