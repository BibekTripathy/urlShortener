"""Regression tests for the findings of the independent M8 review (see DEVLOG, "M8 review fixes")."""

from datetime import UTC, datetime

from conftest import PASSWORD, RecordingSender, auth_headers, make_client, make_settings, register
from sqlalchemy import select, update

from app.models import User

ADMIN = "boss@example.com"
ADMIN_API = "/api/v1/admin/reports"


async def _make_2fa(app, email: str) -> None:
    async with app.state.db.sessionmaker() as s:
        await s.execute(update(User).where(User.email == email).values(
            totp_enabled_at=datetime.now(UTC)))
        await s.commit()


async def _users(app) -> list[tuple]:
    async with app.state.db.sessionmaker() as s:
        rows = await s.execute(select(User.email, User.is_admin).order_by(User.id))
        return [tuple(r) for r in rows]


# --- F2 + F11: admin is decided live from the current settings ---------------------------

async def test_removed_admin_is_refused_on_the_very_next_request(tmp_path):
    settings = make_settings(tmp_path, admin_emails=ADMIN, require_verified_email=False)
    async with make_client(settings) as c:
        h = auth_headers(await register(c, ADMIN))
        await _make_2fa(c.app, ADMIN)
        assert (await c.get(ADMIN_API, headers=h)).status_code == 200
        c.app.state.ctx.settings.admin_emails = ""  # operator removes the address
        # No new login, no restart: the same cookie is refused at once.
        assert (await c.get(ADMIN_API, headers=h)).status_code == 403
        assert (await c.get("/api/v1/auth/me", headers=h)).json()["is_admin"] is False


async def test_startup_with_other_admin_emails_changes_no_users_rows(tmp_path):
    """Preview and production share one database but may have different ADMIN_EMAILS: a cold
    start must write nothing to `users`."""
    async with make_client(make_settings(tmp_path, admin_emails=ADMIN)) as c:
        await register(c, ADMIN)
        await register(c, "pleb@example.com")
        async with c.app.state.db.sessionmaker() as s:
            await s.execute(update(User).where(User.email == "pleb@example.com").values(
                is_admin=True))  # a flag written by some other deployment
            await s.commit()
        before = await _users(c.app)
    async with make_client(make_settings(tmp_path, admin_emails="other@example.com")) as c:
        assert await _users(c.app) == before


async def test_unverified_listed_address_is_not_admin_when_verification_required(tmp_path):
    settings = make_settings(tmp_path, admin_emails=ADMIN)
    mail = RecordingSender()
    async with make_client(settings, email=mail) as c:
        h = auth_headers(await register(c, ADMIN))
        await _make_2fa(c.app, ADMIN)
        assert (await c.get("/api/v1/auth/me", headers=h)).json()["is_admin"] is False
        assert (await c.get(ADMIN_API, headers=h)).status_code == 403
        r = await c.post("/api/v1/auth/verify-email", json={"token": mail.token("verify")})
        assert r.status_code == 200
        assert (await c.get("/api/v1/auth/me", headers=h)).json()["is_admin"] is True
        assert (await c.get(ADMIN_API, headers=h)).status_code == 200


async def test_stored_is_admin_column_grants_nothing(tmp_path):
    async with make_client(make_settings(tmp_path, require_verified_email=False)) as c:
        h = auth_headers(await register(c, "pleb@example.com"))
        await _make_2fa(c.app, "pleb@example.com")
        async with c.app.state.db.sessionmaker() as s:
            await s.execute(update(User).values(is_admin=True))
            await s.commit()
        assert (await c.get(ADMIN_API, headers=h)).status_code == 403


# --- F4: API keys must not multiply the owner's budget -----------------------------------

async def test_two_keys_together_cannot_exceed_the_user_limit(tmp_path):
    async with make_client(make_settings(tmp_path, rate_limit_per_minute=4)) as c:
        h = auth_headers(await register(c, "multi@example.com"))
        keys = []
        for name in ("k1", "k2"):  # two key creations spend 2 of the user's 4
            r = await c.post("/api/v1/keys", headers=h,
                             json={"name": name, "scopes": ["links:write"]})
            assert r.status_code == 201, r.text
            keys.append({"Authorization": f"Bearer {r.json()['key']}"})
        codes = []
        for n in range(6):  # alternate keys: each key alone is well under its own 4
            r = await c.post("/api/v1/links", json={"url": f"https://example.com/{n}"},
                             headers=keys[n % 2])
            codes.append(r.status_code)
        assert codes == [201, 201, 429, 429, 429, 429]
        assert "Retry-After" in r.headers


# --- F5: SQL parameters must not reach the logs ------------------------------------------

async def test_db_errors_do_not_carry_bound_parameters(tmp_path):
    """SQLAlchemy appends `[parameters: (...)]` to DB error messages: emails, token hashes."""
    import pytest
    from sqlalchemy.exc import IntegrityError

    async with make_client(make_settings(tmp_path)) as c:
        await register(c, "dup@example.com")
        async with c.app.state.db.sessionmaker() as s:
            s.add(User(email="dup@example.com", password_hash="SECRET-HASH-VALUE"))
            with pytest.raises(IntegrityError) as e:
                await s.commit()
    assert "dup@example.com" not in str(e.value)
    assert "SECRET-HASH-VALUE" not in str(e.value)


def test_log_scrubber_strips_a_parameters_section():
    from app.logs import scrub_text

    text = "boom [SQL: INSERT INTO users VALUES (?)]\n[parameters: ('a@b.c', 'hash')]\n(Background)"
    out = scrub_text(text)
    assert "a@b.c" not in out and "hash" not in out and "(Background)" in out


# --- F8: a login in flight must not survive a concurrent password reset ------------------

async def _login_racing_a_reset(tmp_path, monkeypatch, *, totp: bool):
    from app import auth, service

    async with make_client(make_settings(tmp_path)) as c:
        await register(c, "race@example.com")
        if totp:
            await _make_2fa(c.app, "race@example.com")
        real = auth.verify_password
        seen = {}
        real_get = service.get_user_by_email

        async def spy_get(s, email):  # keep the request's own session: SQLite allows one writer
            seen["s"] = s
            return await real_get(s, email)

        async def verify_then_reset(stored_hash, password):
            ok = await real(stored_hash, password)  # Argon2 is slow: the reset lands here
            s = seen["s"]
            await s.execute(update(User).where(User.email == "race@example.com").values(
                password_hash=await auth.hash_password("brand new password"),
                password_changed_at=datetime.now(UTC)))
            await s.commit()
            return ok

        monkeypatch.setattr(service, "get_user_by_email", spy_get)
        monkeypatch.setattr(auth, "verify_password", verify_then_reset)
        c.cookies.clear()
        return await c.post("/api/v1/auth/login",
                            json={"email": "race@example.com", "password": PASSWORD})


async def test_login_in_flight_does_not_survive_a_password_reset(tmp_path, monkeypatch):
    r = await _login_racing_a_reset(tmp_path, monkeypatch, totp=False)
    assert r.status_code == 401 and r.json()["detail"] == "invalid email or password"
    assert "shrt_session" not in r.headers.get("set-cookie", "")


async def test_stale_owner_edit_does_not_undisable_the_cache_entry(tmp_path, monkeypatch):
    """F9: an admin disables the link between the owner's PATCH loading it and caching it."""
    from app import service
    from app.cache import link_key
    from app.models import Link

    async with make_client(make_settings(tmp_path, require_verified_email=False)) as c:
        h = auth_headers(await register(c, "owner@example.com"))
        r = await c.post("/api/v1/links", headers=h,
                         json={"url": "https://example.com/x", "alias": "stale01"})
        assert r.status_code == 201, r.text
        real = service.update_link

        async def disable_then_update(s, link, changes):
            # The admin's disable lands after the row was loaded; `link` stays stale.
            await s.execute(update(Link).where(Link.id == link.id).values(
                disabled_at=datetime.now(UTC), disabled_reason="spam"
            ).execution_options(synchronize_session=False))
            await s.commit()
            return await real(s, link, changes)

        monkeypatch.setattr(service, "update_link", disable_then_update)
        r = await c.patch("/api/v1/links/stale01", json={"max_clicks": 5}, headers=h)
        assert r.status_code == 200, r.text
        entry = await c.app.state.cache.get(link_key("sho.rt", "stale01"))
        assert entry is not None and entry.flagged is True


async def test_mfa_step_is_not_issued_after_a_password_reset(tmp_path, monkeypatch):
    r = await _login_racing_a_reset(tmp_path, monkeypatch, totp=True)
    assert r.status_code == 401
    assert "shrt_mfa" not in r.headers.get("set-cookie", "")


# --- NUL bytes: Postgres text columns reject them, SQLite does not -----------------------

NUL = "bad\x00byte"


async def test_nul_in_a_public_report_is_a_422_not_a_500(client):
    ok = {"short_url": "http://sho.rt/abc1234", "category": "spam"}
    bad = {
        "short_url": f"http://sho.rt/ab{NUL}",
        "details": NUL,
        "reporter_email": "a\x00@example.com",
    }
    for field, value in bad.items():
        r = await client.post("/api/v1/reports", json={**ok, field: value})
        assert r.status_code == 422, (field, r.status_code)
    assert (await client.post("/api/v1/reports", json=ok)).status_code == 202


async def test_nul_in_admin_and_key_text_is_a_422(tmp_path):
    settings = make_settings(tmp_path, admin_emails=ADMIN, require_verified_email=False)
    async with make_client(settings) as c:
        h = auth_headers(await register(c, ADMIN))
        await _make_2fa(c.app, ADMIN)
        r = await c.post("/api/v1/keys", headers=h, json={"name": NUL, "scopes": ["links:read"]})
        assert r.status_code == 422
        r = await c.post("/api/v1/admin/links/1/disable", headers=h, json={"reason": NUL})
        assert r.status_code == 422
        r = await c.post("/api/v1/admin/reports/dismiss", headers=h,
                         json={"host": "sho.rt", "code": f"a{NUL}"})
        assert r.status_code == 422
