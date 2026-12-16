"""Same-second session revocation for password change and password reset: both bump
`users.session_gen` in the same UPDATE that stamps `password_changed_at`, so a cookie minted
in the same second as the change no longer survives it."""

import time
from datetime import UTC, datetime

import jwt
from conftest import PASSWORD, auth_headers, register, session_token
from sqlalchemy import select
from test_password_reset import CHANGE, FORGOT, ME, NEW, RESET
from test_session_gen import (
    _start_of_second,
    claims,
    email_for,
    gen_of,
    mint,
    mint_pending,
    until_same_second,
)
from test_totp import code_at, enrol, finish

from app.models import User


async def changed_floor(client, user_id: int = 1) -> int:
    async with client.app.state.db.sessionmaker() as s:
        at = await s.scalar(select(User.password_changed_at).where(User.id == user_id))
    return int(at.replace(tzinfo=UTC).timestamp())


async def _change(client, token):
    return await client.post(
        CHANGE, json={"current_password": PASSWORD, "new_password": NEW},
        headers=auth_headers(token),
    )


async def _reset(client, mail, email="user@example.com"):
    await client.post(FORGOT, json={"email": email})
    return await client.post(RESET, json={"token": mail.token("reset"), "password": NEW})


async def test_a_cookie_minted_in_the_same_second_as_a_password_change_is_rejected(client):
    async def attempt(n: int) -> bool:
        uid = n + 1
        token = await register(client, email_for(n))
        _start_of_second()
        same_second = mint(client, gen=0, iat=datetime.fromtimestamp(int(time.time()), UTC), user_id=uid)
        r = await _change(client, token)
        assert r.status_code == 200, r.text
        # Guard: the minted cookie really shares the change's second.
        if claims(client, same_second)["iat"] < await changed_floor(client, uid):
            return False
        assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 401
        assert (await client.get(ME, headers=auth_headers(token))).status_code == 401
        return True

    await until_same_second(attempt)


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

    async def attempt(n: int) -> bool:
        uid, email = n + 1, email_for(n)
        await register(client, email)
        await client.post(FORGOT, json={"email": email})
        raw = mail.token("reset")  # slow setup first: only mint and reset share the window
        _start_of_second()
        same_second = mint(client, gen=0, iat=datetime.fromtimestamp(int(time.time()), UTC), user_id=uid)
        r = await client.post(RESET, json={"token": raw, "password": NEW})
        assert r.status_code == 204
        assert session_token(r) is None  # still no cookie from a reset
        if claims(client, same_second)["iat"] < await changed_floor(client, uid):
            return False
        assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 401
        login = "/api/v1/auth/login"
        ok = await client.post(login, json={"email": email, "password": NEW})
        assert claims(client, session_token(ok))["gen"] == 1
        assert (await client.get(ME, headers=auth_headers(session_token(ok)))).status_code == 200
        return True

    await until_same_second(attempt)


async def _row(client):
    async with client.app.state.db.sessionmaker() as s:
        user = await s.get(User, 1)
        return user.password_hash, user.email_verified_at, user.session_gen


async def test_reset_marks_the_mailbox_verified_changes_the_hash_and_bumps_the_gen(
    strict_client, mail
):
    client = strict_client
    await register(client)
    old_hash, verified, gen = await _row(client)
    assert verified is None and gen == 0
    assert (await _reset(client, mail)).status_code == 204
    new_hash, verified, gen = await _row(client)
    assert new_hash != old_hash and verified is not None and gen == 1
    login = "/api/v1/auth/login"
    assert (await client.post(login, json={"email": "user@example.com", "password": PASSWORD})
            ).status_code == 401
    assert (await client.post(login, json={"email": "user@example.com", "password": NEW})
            ).status_code == 200


async def test_reset_leaves_an_already_verified_stamp_alone_and_still_bumps_the_gen(
    strict_client, mail
):
    client = strict_client
    await register(client)
    stamp = datetime(2026, 1, 2, 3, 4, 5)
    async with client.app.state.db.sessionmaker() as s:
        user = await s.get(User, 1)
        user.email_verified_at = stamp
        await s.commit()
    old_hash, _, _ = await _row(client)
    assert (await _reset(client, mail)).status_code == 204
    new_hash, verified, gen = await _row(client)
    assert verified.replace(tzinfo=None) == stamp and gen == 1 and new_hash != old_hash


async def test_a_pending_mfa_cookie_from_before_a_reset_is_rejected_even_in_the_same_second(
    strict_client, mail
):
    client = strict_client

    async def attempt(n: int) -> bool:
        uid, email = n + 1, email_for(n)
        _, secret, _ = await enrol(client, email=email)
        gen = await gen_of(client, uid)
        await client.post(FORGOT, json={"email": email})
        raw = mail.token("reset")
        code = code_at(secret, 1)
        _start_of_second()
        pending = mint_pending(client, gen, uid)  # minted directly: no Argon2 login in the window
        assert (
            await client.post(RESET, json={"token": raw, "password": NEW})
        ).status_code == 204
        iat = jwt.decode(pending, options={"verify_signature": False})["iat"]
        if iat < await changed_floor(client, uid):  # same second: only the gen can catch it
            return False
        done = await finish(client, pending, code)
        assert (done.status_code, done.json()["detail"]) == (401, "login expired, start again")
        return True

    await until_same_second(attempt)
