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


def email_for(n: int) -> str:
    """The e-mail of the n-th attempt's user (user id n + 1 in a fresh test database)."""
    return "user@example.com" if n == 0 else f"user{n}@example.com"


def mint_pending(client, gen: int, user_id: int = 1) -> str:
    """A pending-2FA cookie minted directly (same key and claims the app uses): no Argon2 login,
    so it can be issued inside a same-second window."""
    key = totp.crypto.derive_key(client.app.state.ctx.settings.secret_key, "mfa-cookie-v1")
    now = int(time.time())
    return jwt.encode(
        {"sub": str(user_id), "iat": now, "exp": now + 250, "typ": "mfa", "gen": gen}, key, "HS256"
    )


async def until_same_second(attempt, tries: int = 3) -> None:
    """Run `attempt(n)` until it lands inside one second. An attempt registers its own fresh user
    (`email_for(n)`, id n + 1), mints, revokes, then checks that the minted cookie's iat is at or
    after the revocation floor; if the second turned over first it returns False WITHOUT having
    asserted anything, and the next attempt redoes it all. It returns True only after its
    assertions ran on an attempt where the same second held, so they are never skipped."""
    for n in range(tries):
        if await attempt(n):
            return
    pytest.fail(f"never landed mint and revocation in one second in {tries} attempts")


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
    async def attempt(n: int) -> bool:
        uid = n + 1
        await register(client, email_for(n))
        _start_of_second()
        same_second = mint(client, gen=0, iat=datetime.fromtimestamp(int(time.time()), UTC), user_id=uid)
        r = await client.post(REVOKE, headers=auth_headers(mint(client, gen=0, user_id=uid)))
        assert r.status_code == 204
        # Guard: the minted cookie shares the revocation's second (the iat-only rule would pass it).
        floor = int((await sessions_valid_after(client, uid)).replace(tzinfo=UTC).timestamp())
        if claims(client, same_second)["iat"] < floor:
            return False
        assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 401
        return True

    await until_same_second(attempt)


async def test_a_cookie_minted_in_the_same_second_as_2fa_enable_is_rejected(client):
    async def attempt(n: int) -> bool:
        uid = n + 1
        await register(client, email_for(n))
        setup_token = mint(client, gen=0, user_id=uid)
        secret = (await client.post(f"{P}/2fa/setup", headers=auth_headers(setup_token))).json()["secret"]
        code = code_at(secret)
        _start_of_second()
        same_second = mint(client, gen=0, user_id=uid)
        r = await client.post(
            f"{P}/2fa/enable", json={"code": code}, headers=auth_headers(same_second)
        )
        assert r.status_code == 200, r.text
        floor = int((await sessions_valid_after(client, uid)).replace(tzinfo=UTC).timestamp())
        if claims(client, same_second)["iat"] < floor:
            return False
        assert (await client.get(ME, headers=auth_headers(same_second))).status_code == 401
        fresh = session_token(r)
        assert claims(client, fresh)["gen"] == await gen_of(client, uid) == 1
        assert (await client.get(ME, headers=auth_headers(fresh))).status_code == 200
        return True

    await until_same_second(attempt)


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


async def test_a_real_pending_mfa_cookie_carries_the_current_gen(client):
    await enrol(client)
    gen = await gen_of(client)
    r = await client.post(f"{P}/login", json={"email": "user@example.com", "password": PASSWORD})
    pending = next(
        h.split("=", 1)[1].split(";", 1)[0]
        for h in r.headers.get_list("set-cookie")
        if h.startswith(f"{totp.MFA_COOKIE}=")
    )
    key = totp.crypto.derive_key(client.app.state.ctx.settings.secret_key, "mfa-cookie-v1")
    assert jwt.decode(pending, key, algorithms=["HS256"])["gen"] == gen


async def test_a_pending_mfa_cookie_from_the_same_second_as_a_revoke_cannot_finish(client):
    async def attempt(n: int) -> bool:
        uid = n + 1
        token, secret, _ = await enrol(client, email=email_for(n))
        gen = await gen_of(client, uid)
        code = code_at(secret, 1)
        _start_of_second()
        pending = mint_pending(client, gen, uid)
        assert (await client.post(REVOKE, headers=auth_headers(token))).status_code == 204
        floor = int((await sessions_valid_after(client, uid)).replace(tzinfo=UTC).timestamp())
        if jwt.decode(pending, options={"verify_signature": False})["iat"] < floor:
            return False
        done = await finish(client, pending, code)
        assert (done.status_code, done.json()["detail"]) == (401, "login expired, start again")
        return True

    await until_same_second(attempt)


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
