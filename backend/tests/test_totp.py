"""TOTP 2FA: enrolment, two-step login, replay guard, recovery codes, key rotation."""

import asyncio
import time
from datetime import UTC, datetime

import jwt
import pyotp
from conftest import (
    PASSWORD,
    auth_headers,
    make_client,
    make_settings,
    register,
    session_token,
)
from sqlalchemy import select

from app import crypto, totp
from app.models import RecoveryCode, User

P = "/api/v1/auth"
EMAIL = "user@example.com"


def code_at(secret: str, offset: int = 0) -> str:
    """The authenticator's code for the current step (+ `offset` steps)."""
    return pyotp.TOTP(secret).at(int(time.time()) + offset * 30)


async def enrol(client, mail=None, email=EMAIL):
    """Register, set up and enable 2FA. Returns (session token, secret, recovery codes)."""
    token = await register(client, email)
    h = auth_headers(token)
    setup = await client.post(f"{P}/2fa/setup", headers=h)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    r = await client.post(f"{P}/2fa/enable", json={"code": code_at(secret)}, headers=h)
    assert r.status_code == 200, r.text
    # Enabling 2FA revokes older sessions (bug 4); the response carries this device's new cookie.
    fresh = session_token(r)
    assert fresh
    return fresh, secret, r.json()["recovery_codes"]


def mfa_cookie(response) -> str | None:
    for header in response.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        if name == totp.MFA_COOKIE:
            return rest.split(";", 1)[0]
    return None


async def password_step(client, email=EMAIL):
    r = await client.post(f"{P}/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200
    return r


async def finish(client, cookie, code):
    return await client.post(
        f"{P}/login/mfa", json={"code": code}, headers={"Cookie": f"{totp.MFA_COOKIE}={cookie}"}
    )


# --- enrolment -------------------------------------------------------------------------------


async def test_setup_returns_uri_and_qr_but_does_not_enable(client):
    h = auth_headers(await register(client))
    r = await client.post(f"{P}/2fa/setup", headers=h)
    body = r.json()
    assert r.status_code == 200
    assert body["otpauth_uri"].startswith("otpauth://totp/") and body["secret"] in body["otpauth_uri"]
    assert "issuer=urlShortener" in body["otpauth_uri"]
    assert body["qr_data_uri"].startswith("data:image/svg+xml")
    assert (await client.get(f"{P}/me", headers=h)).json()["totp_enabled"] is False
    # Not enabled: a normal one-step login still works until a code is confirmed.
    assert session_token(await password_step(client)) is not None


async def test_secret_is_stored_encrypted(client):
    h = auth_headers(await register(client))
    secret = (await client.post(f"{P}/2fa/setup", headers=h)).json()["secret"]
    async with client.app.state.db.sessionmaker() as s:
        stored = (await s.get(User, 1)).totp_secret_enc
    assert stored and secret not in stored
    assert crypto.decrypt_secret(client.app.state.ctx.settings.secret_key, stored) == secret


async def test_enable_needs_a_correct_code_and_returns_ten_recovery_codes(client):
    token, _secret, codes = await enrol(client)
    assert len(codes) == len(set(codes)) == 10
    assert all(len(c.replace("-", "")) == 16 and c.count("-") == 3 for c in codes)
    me = await client.get(f"{P}/me", headers=auth_headers(token))
    assert me.json()["totp_enabled"] is True
    async with client.app.state.db.sessionmaker() as s:
        hashes = (await s.scalars(select(RecoveryCode.code_hash))).all()
    assert len(hashes) == 10 and not set(hashes) & set(codes)  # hashed, not plaintext


async def test_wrong_code_does_not_enable(client):
    h = auth_headers(await register(client))
    secret = (await client.post(f"{P}/2fa/setup", headers=h)).json()["secret"]
    bad = f"{(int(code_at(secret)) + 1) % 1_000_000:06d}"
    r = await client.post(f"{P}/2fa/enable", json={"code": bad}, headers=h)
    assert (r.status_code, r.json()["detail"]) == (400, "invalid code")
    assert (await client.get(f"{P}/me", headers=h)).json()["totp_enabled"] is False


async def test_setup_again_replaces_a_pending_secret_but_not_an_enabled_one(client):
    h = auth_headers(await register(client))
    first = (await client.post(f"{P}/2fa/setup", headers=h)).json()["secret"]
    second = (await client.post(f"{P}/2fa/setup", headers=h)).json()["secret"]
    assert first != second
    enabled = await client.post(f"{P}/2fa/enable", json={"code": code_at(second)}, headers=h)
    h = auth_headers(session_token(enabled))  # enabling re-issues this device's cookie
    assert (await client.post(f"{P}/2fa/setup", headers=h)).status_code == 409
    assert (await client.post(
        f"{P}/2fa/enable", json={"code": code_at(second, 1)}, headers=h)).status_code == 409


async def test_enable_and_disable_send_notice_emails(strict_client, mail):
    token, secret, _ = await enrol(strict_client)
    assert mail.last("2fa_enabled").to == EMAIL
    r = await strict_client.post(
        f"{P}/2fa/disable", json={"password": PASSWORD, "code": code_at(secret, 1)},
        headers=auth_headers(token),
    )
    assert r.status_code == 204
    assert mail.last("2fa_disabled").to == EMAIL


# --- two-step login ----------------------------------------------------------------------------


async def test_login_with_2fa_returns_mfa_required_and_no_session(client):
    await enrol(client)
    r = await password_step(client)
    assert r.json() == {"mfa_required": True}
    assert session_token(r) is None
    cookie = next(h for h in r.headers.get_list("set-cookie") if h.startswith(totp.MFA_COOKIE))
    low = cookie.lower()
    assert "httponly" in low and "samesite=lax" in low and "max-age=300" in low
    assert "path=/api/v1/auth/login" in low


async def test_login_wrong_password_still_gives_no_mfa_hint(client):
    await enrol(client)
    r = await client.post(f"{P}/login", json={"email": EMAIL, "password": "wrong password"})
    assert r.status_code == 401 and mfa_cookie(r) is None


async def test_second_step_with_a_totp_code_logs_in(client):
    _, secret, _ = await enrol(client)
    cookie = mfa_cookie(await password_step(client))
    # The enabling code used step t: the next step's code is the fresh one.
    r = await finish(client, cookie, code_at(secret, 1))
    assert r.status_code == 200 and set(r.json()) == {"id", "email", "created_at"}
    token = session_token(r)
    assert (await client.get(f"{P}/me", headers=auth_headers(token))).status_code == 200
    assert 'shrt_mfa=""' in "".join(r.headers.get_list("set-cookie")) or "Max-Age=0" in "".join(
        r.headers.get_list("set-cookie"))


async def test_replayed_code_is_rejected(client):
    _, secret, _ = await enrol(client)
    code = code_at(secret, 1)
    assert (await finish(client, mfa_cookie(await password_step(client)), code)).status_code == 200
    again = await finish(client, mfa_cookie(await password_step(client)), code)
    assert (again.status_code, again.json()["detail"]) == (401, "invalid code")


async def test_the_confirming_code_cannot_be_replayed_at_login(client):
    _, secret, _ = await enrol(client)
    r = await finish(client, mfa_cookie(await password_step(client)), code_at(secret))
    assert r.status_code == 401


async def test_older_steps_than_the_last_accepted_are_rejected(client):
    _, secret, _ = await enrol(client)
    assert (await finish(
        client, mfa_cookie(await password_step(client)), code_at(secret, 1))).status_code == 200
    older = await finish(client, mfa_cookie(await password_step(client)), code_at(secret, -1))
    assert older.status_code == 401


async def test_concurrent_submissions_of_one_code_succeed_once(client):
    _, secret, _ = await enrol(client)
    code = code_at(secret, 1)
    sm = client.app.state.db.sessionmaker
    async with sm() as s:
        user = await s.get(User, 1)  # loaded outside the race: see DEVLOG "M8 A", failure 1

    async def attempt():
        async with sm() as s:  # first statement of this transaction is the guarded UPDATE
            return await totp.check_totp(client.app.state.ctx.settings, s, user, code)

    results = await asyncio.gather(*[attempt() for _ in range(6)])
    assert results.count(True) == 1


async def test_wrong_code_is_401(client):
    _, secret, _ = await enrol(client)
    bad = f"{(int(code_at(secret, 1)) + 1) % 1_000_000:06d}"
    r = await finish(client, mfa_cookie(await password_step(client)), bad)
    assert (r.status_code, r.json()["detail"]) == (401, "invalid code")


async def test_recovery_code_works_exactly_once(client):
    _, _, codes = await enrol(client)
    code = codes[0].upper()  # case and dashes are normalised
    ok = await finish(client, mfa_cookie(await password_step(client)), code)
    assert ok.status_code == 200 and session_token(ok)
    again = await finish(client, mfa_cookie(await password_step(client)), codes[0])
    assert again.status_code == 401
    other = await finish(client, mfa_cookie(await password_step(client)), codes[1].replace("-", ""))
    assert other.status_code == 200


async def test_missing_or_tampered_pending_cookie_is_401(client):
    await enrol(client)
    none = await client.post(f"{P}/login/mfa", json={"code": "123456"})
    assert (none.status_code, none.json()["detail"]) == (401, "login expired, start again")
    cookie = mfa_cookie(await password_step(client))
    assert (await finish(client, cookie[:-3] + "abc", "123456")).status_code == 401


async def test_expired_pending_cookie_is_rejected(client):
    _, secret, _ = await enrol(client)
    key = totp.crypto.derive_key(client.app.state.ctx.settings.secret_key, "mfa-cookie-v1")
    past = int(time.time()) - 400
    stale = jwt.encode({"sub": "1", "iat": past, "exp": past + 300, "typ": "mfa"}, key, "HS256")
    r = await finish(client, stale, code_at(secret, 1))
    assert (r.status_code, r.json()["detail"]) == (401, "login expired, start again")


async def test_a_session_cookie_is_not_a_pending_cookie_and_vice_versa(client):
    token, secret, _ = await enrol(client)
    # session JWT used as shrt_mfa
    assert (await finish(client, token, code_at(secret, 1))).status_code == 401
    # pending cookie used as a session
    cookie = mfa_cookie(await password_step(client))
    assert (await client.get(f"{P}/me", headers=auth_headers(cookie))).status_code == 401
    # signed with the raw secret instead of the derived key
    now = int(time.time())
    forged = jwt.encode(
        {"sub": "1", "iat": now, "exp": now + 300, "typ": "mfa"},
        client.app.state.ctx.settings.secret_key, "HS256",
    )
    assert (await finish(client, forged, code_at(secret, 1))).status_code == 401


async def test_password_change_between_the_steps_cancels_the_login(client):
    _, secret, _ = await enrol(client)
    cookie = mfa_cookie(await password_step(client))
    async with client.app.state.db.sessionmaker() as s:
        user = await s.get(User, 1)
        user.password_changed_at = datetime.fromtimestamp(time.time() + 5, UTC)
        await s.commit()
    assert (await finish(client, cookie, code_at(secret, 1))).status_code == 401


async def test_mfa_attempts_are_rate_limited(tmp_path):
    settings = make_settings(tmp_path, login_rate_limit_per_minute=6)
    async with make_client(settings) as c:
        await enrol(c)
        cookie = mfa_cookie(await password_step(c))
        codes = [(await finish(c, cookie, "000000")).status_code for _ in range(8)]
    assert 429 in codes and codes[0] == 401


# --- disable -----------------------------------------------------------------------------------


async def test_disable_needs_password_and_code(client):
    token, secret, _ = await enrol(client)
    h = auth_headers(token)
    path = f"{P}/2fa/disable"
    assert (await client.post(
        path, json={"password": "wrong password", "code": code_at(secret, 1)}, headers=h
    )).status_code == 403
    bad = f"{(int(code_at(secret, 1)) + 1) % 1_000_000:06d}"
    assert (await client.post(
        path, json={"password": PASSWORD, "code": bad}, headers=h)).status_code == 403
    assert (await client.get(f"{P}/me", headers=h)).json()["totp_enabled"] is True
    ok = await client.post(path, json={"password": PASSWORD, "code": code_at(secret, 1)}, headers=h)
    assert ok.status_code == 204
    assert (await client.get(f"{P}/me", headers=h)).json()["totp_enabled"] is False
    async with client.app.state.db.sessionmaker() as s:
        user = await s.get(User, 1)
        assert (user.totp_secret_enc, user.totp_last_step) == (None, None)
        assert (await s.scalars(select(RecoveryCode))).all() == []
    assert session_token(await password_step(client)) is not None  # one-step login again


async def test_disable_can_use_a_recovery_code(client):
    token, _, codes = await enrol(client)
    r = await client.post(
        f"{P}/2fa/disable", json={"password": PASSWORD, "code": codes[3]},
        headers=auth_headers(token),
    )
    assert r.status_code == 204


async def test_disable_when_not_enabled_is_409(client):
    h = auth_headers(await register(client))
    r = await client.post(f"{P}/2fa/disable", json={"password": PASSWORD, "code": "123456"}, headers=h)
    assert r.status_code == 409


async def test_2fa_routes_need_a_session_and_csrf(client):
    assert (await client.post(f"{P}/2fa/setup")).status_code == 401
    token = await register(client)
    assert (await client.post(
        f"{P}/2fa/setup", headers=auth_headers(token, csrf=False))).status_code == 403


# --- SECRET_KEY rotation ---------------------------------------------------------------------


async def test_rotated_secret_key_fails_closed_but_recovery_codes_still_work(tmp_path):
    async with make_client(make_settings(tmp_path)) as c:
        _, secret, codes = await enrol(c)
    rotated = make_settings(tmp_path, secret_key="a-completely-different-secret-key-value-1234")
    async with make_client(rotated) as c:
        cookie = mfa_cookie(await password_step(c))
        assert (await finish(c, cookie, code_at(secret, 1))).status_code == 401  # fail closed
        ok = await finish(c, mfa_cookie(await password_step(c)), codes[0])
        assert ok.status_code == 200
