"""Forgot / reset / change password: enumeration parity, global logout, notices."""

from datetime import UTC, datetime, timedelta

import jwt
from conftest import PASSWORD, auth_headers, make_client, make_settings, register, session_token
from sqlalchemy import func, select

from app import auth, tokens
from app.models import User, UserToken

FORGOT, RESET = "/api/v1/auth/forgot-password", "/api/v1/auth/reset-password"
CHANGE, LOGIN, ME = "/api/v1/auth/change-password", "/api/v1/auth/login", "/api/v1/auth/me"
NEW = "a brand new password"


def old_session(client, user_id: int = 1) -> str:
    """A session cookie issued 100 seconds ago (a real one issued earlier in the test would
    share the second with the change, which is deliberately tolerated)."""
    past = datetime.now(UTC) - timedelta(seconds=100)
    payload = {"sub": str(user_id), "iat": past, "exp": past + timedelta(days=7)}
    return jwt.encode(payload, client.app.state.ctx.settings.secret_key, algorithm="HS256")


async def _count_tokens(client) -> int:
    async with client.app.state.db.sessionmaker() as s:
        return await s.scalar(select(func.count()).select_from(UserToken))


# --- forgot-password -------------------------------------------------------------------------


async def test_forgot_is_identical_for_known_and_unknown_addresses(strict_client, mail):
    await register(strict_client, "known@example.com")
    mail.sent.clear()
    known = await strict_client.post(FORGOT, json={"email": "Known@Example.com"})
    unknown = await strict_client.post(FORGOT, json={"email": "nobody@example.com"})
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json()) == (202, {})
    # The mail goes only to the real account, and its text carries a one-time link.
    assert [m.to for m in mail.sent] == ["known@example.com"]
    assert "http://sho.rt/app/reset-password?token=" in mail.last("reset").text


async def test_forgot_writes_nothing_in_the_foreground_for_unknown_addresses(
    strict_client, monkeypatch
):
    """All work (lookup, token, mail) is a background task; an unknown address never inserts."""
    await register(strict_client, "known@example.com")
    before = await _count_tokens(strict_client)
    await strict_client.post(FORGOT, json={"email": "nobody@example.com"})
    assert await _count_tokens(strict_client) == before


async def test_forgot_rejects_malformed_addresses_only(strict_client):
    assert (await strict_client.post(FORGOT, json={"email": "not-an-email"})).status_code == 422


async def test_forgot_is_rate_limited_per_ip_and_per_email(tmp_path, mail):
    settings = make_settings(tmp_path, email_rate_limit_per_hour=3)
    async with make_client(settings, email=mail) as c:
        same = [(await c.post(FORGOT, json={"email": "a@example.com"})).status_code
                for _ in range(4)]
    assert same == [202, 202, 202, 429]
    # A different address hits the per-IP bucket instead (charged on every call).
    settings = make_settings(tmp_path, "b.db", email_rate_limit_per_hour=3)
    async with make_client(settings, email=mail) as c:
        codes = [
            (await c.post(FORGOT, json={"email": f"u{i}@example.com"})).status_code
            for i in range(4)
        ]
    assert codes == [202, 202, 202, 429]


async def test_send_failure_does_not_change_the_response(tmp_path):
    class Boom:
        delivers = True

        async def send(self, msg):
            raise RuntimeError("smtp down")

    async with make_client(make_settings(tmp_path), email=Boom()) as c:
        await register(c, "known@example.com")
        r = await c.post(FORGOT, json={"email": "known@example.com"})
        assert (r.status_code, r.json()) == (202, {})


# --- reset-password --------------------------------------------------------------------------


async def _request_reset(client, mail, email="user@example.com") -> str:
    await client.post(FORGOT, json={"email": email})
    return mail.token("reset")


async def test_reset_sets_password_logs_out_old_sessions_and_notifies(strict_client, mail):
    await register(strict_client)
    old = old_session(strict_client)
    assert (await strict_client.get(ME, headers=auth_headers(old))).status_code == 200
    raw = await _request_reset(strict_client, mail)
    r = await strict_client.post(RESET, json={"token": raw, "password": NEW})
    assert r.status_code == 204
    assert (await strict_client.get(ME, headers=auth_headers(old))).status_code == 401
    assert (await strict_client.post(
        LOGIN, json={"email": "user@example.com", "password": PASSWORD})).status_code == 401
    ok = await strict_client.post(LOGIN, json={"email": "user@example.com", "password": NEW})
    assert ok.status_code == 200
    assert mail.last("password_changed").to == "user@example.com"


async def test_reset_does_not_log_in(strict_client, mail):
    await register(strict_client)
    raw = await _request_reset(strict_client, mail)
    r = await strict_client.post(RESET, json={"token": raw, "password": NEW})
    assert session_token(r) is None


async def test_reset_marks_an_unverified_mailbox_verified(strict_client, mail):
    token = await register(strict_client)
    assert (await strict_client.get(ME, headers=auth_headers(token))).json()["email_verified"] is False
    raw = await _request_reset(strict_client, mail)
    await strict_client.post(RESET, json={"token": raw, "password": NEW})
    me = await strict_client.get(ME, headers=auth_headers(old_session(strict_client)))
    # (old cookie is dead now; check the row directly)
    assert me.status_code == 401
    async with strict_client.app.state.db.sessionmaker() as s:
        assert (await s.get(User, 1)).email_verified_at is not None


async def test_reset_token_is_single_use_and_expires(strict_client, mail):
    await register(strict_client)
    raw = await _request_reset(strict_client, mail)
    assert (await strict_client.post(RESET, json={"token": raw, "password": NEW})).status_code == 204
    again = await strict_client.post(RESET, json={"token": raw, "password": "another password"})
    assert (again.status_code, again.json()["detail"]) == (400, "invalid or expired link")
    async with strict_client.app.state.db.sessionmaker() as s:
        stale = await tokens.issue(s, 1, tokens.RESET, -1)
    assert (await strict_client.post(
        RESET, json={"token": stale, "password": NEW})).status_code == 400


async def test_reset_expiry_is_thirty_minutes(strict_client, mail):
    await register(strict_client)
    await _request_reset(strict_client, mail)
    async with strict_client.app.state.db.sessionmaker() as s:
        row = (await s.execute(
            select(UserToken).where(UserToken.kind == "reset"))).scalar_one()
    delta = row.expires_at.replace(tzinfo=UTC) - row.created_at.replace(tzinfo=UTC)
    assert timedelta(minutes=29) < delta <= timedelta(minutes=30, seconds=5)


async def test_a_newer_reset_link_kills_the_older_one(strict_client, mail):
    await register(strict_client)
    first = await _request_reset(strict_client, mail)
    second = await _request_reset(strict_client, mail)
    assert first != second
    assert (await strict_client.post(RESET, json={"token": first, "password": NEW})).status_code == 400
    assert (await strict_client.post(RESET, json={"token": second, "password": NEW})).status_code == 204


async def test_reset_validates_the_password_length(strict_client, mail):
    await register(strict_client)
    raw = await _request_reset(strict_client, mail)
    assert (await strict_client.post(RESET, json={"token": raw, "password": "short"})).status_code == 422
    # A rejected body must not have burned the token.
    assert (await strict_client.post(RESET, json={"token": raw, "password": NEW})).status_code == 204


async def test_verify_token_cannot_reset_a_password(strict_client, mail):
    await register(strict_client)
    r = await strict_client.post(RESET, json={"token": mail.token("verify"), "password": NEW})
    assert r.status_code == 400


# --- change-password -------------------------------------------------------------------------


async def test_change_reissues_this_cookie_and_kills_the_others(strict_client, mail):
    await register(strict_client)
    mine, other = old_session(strict_client), old_session(strict_client)
    r = await strict_client.post(
        CHANGE, json={"current_password": PASSWORD, "new_password": NEW},
        headers=auth_headers(mine),
    )
    assert r.status_code == 200
    assert set(r.json()) == {"id", "email", "created_at"}
    fresh = session_token(r)
    assert fresh and auth.decode_token(fresh, strict_client.app.state.ctx.settings.secret_key) == 1
    assert (await strict_client.get(ME, headers=auth_headers(fresh))).status_code == 200
    assert (await strict_client.get(ME, headers=auth_headers(mine))).status_code == 401
    assert (await strict_client.get(ME, headers=auth_headers(other))).status_code == 401
    assert mail.last("password_changed").to == "user@example.com"
    login = await strict_client.post(LOGIN, json={"email": "user@example.com", "password": NEW})
    assert login.status_code == 200


async def test_change_with_a_wrong_current_password_is_403_not_401(strict_client):
    token = await register(strict_client)
    r = await strict_client.post(
        CHANGE, json={"current_password": "wrong password", "new_password": NEW},
        headers=auth_headers(token),
    )
    assert (r.status_code, r.json()["detail"]) == (403, "current password is incorrect")
    ok = await strict_client.post(
        LOGIN, json={"email": "user@example.com", "password": PASSWORD})
    assert ok.status_code == 200  # nothing changed


async def test_change_needs_a_session_and_csrf(strict_client):
    body = {"current_password": PASSWORD, "new_password": NEW}
    assert (await strict_client.post(CHANGE, json=body)).status_code == 401
    token = await register(strict_client)
    r = await strict_client.post(CHANGE, json=body, headers=auth_headers(token, csrf=False))
    assert r.status_code == 403


async def test_change_attempts_are_rate_limited(tmp_path):
    settings = make_settings(tmp_path, login_rate_limit_per_minute=3)
    async with make_client(settings) as c:
        h = auth_headers(await register(c))
        body = {"current_password": "wrong password", "new_password": NEW}
        codes = [(await c.post(CHANGE, json=body, headers=h)).status_code for _ in range(5)]
    assert 429 in codes and codes[:2] == [403, 403]
