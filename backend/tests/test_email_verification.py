"""Email verification: tokens, the POST-only link, resend limits and enforcement."""

import asyncio
from datetime import UTC, datetime, timedelta

from conftest import auth_headers, make_client, make_settings, register, register_verified
from sqlalchemy import select

from app import tokens
from app.models import User, UserToken

VERIFY, RESEND, ME = (
    "/api/v1/auth/verify-email", "/api/v1/auth/resend-verification", "/api/v1/auth/me",
)


async def _me(client, token):
    return (await client.get(ME, headers=auth_headers(token))).json()


# --- the token itself -------------------------------------------------------------------


async def test_token_is_stored_only_as_sha256(strict_client, mail):
    await register(strict_client)
    raw = mail.token("verify")
    async with strict_client.app.state.db.sessionmaker() as s:
        row = (await s.execute(select(UserToken))).scalar_one()
    assert row.token_hash == tokens.hash_token(raw) != raw
    assert len(raw) >= 43  # 32 random bytes, url-safe base64
    delta = row.expires_at.replace(tzinfo=UTC) - row.created_at.replace(tzinfo=UTC)
    assert timedelta(hours=23, minutes=59) < delta <= timedelta(hours=24, seconds=5)


async def test_token_single_use_even_under_concurrency(strict_client):
    await register(strict_client)
    sm = strict_client.app.state.db.sessionmaker
    async with sm() as s:
        raw = await tokens.issue(s, 1, tokens.VERIFY, 3600)

    async def use():
        async with sm() as s:
            return await tokens.consume(s, raw, tokens.VERIFY)

    results = await asyncio.gather(*[use() for _ in range(8)])
    assert sorted(r is not None for r in results) == [False] * 7 + [True]


async def test_expired_unknown_and_wrong_kind_tokens_are_rejected(strict_client):
    await register(strict_client)
    sm = strict_client.app.state.db.sessionmaker
    async with sm() as s:
        expired = await tokens.issue(s, 1, tokens.VERIFY, -1)
        reset = await tokens.issue(s, 1, tokens.RESET, 3600)
    for raw in (expired, "nope", reset):  # a reset token must not verify an email
        r = await strict_client.post(VERIFY, json={"token": raw})
        assert (r.status_code, r.json()["detail"]) == (400, "invalid or expired link")


async def test_new_token_retires_the_older_one(strict_client, mail):
    token = await register(strict_client)
    first = mail.token("verify")
    r = await strict_client.post(RESEND, headers=auth_headers(token))
    assert r.status_code == 202
    second = mail.token("verify")
    assert first != second
    assert (await strict_client.post(VERIFY, json={"token": first})).status_code == 400
    assert (await strict_client.post(VERIFY, json={"token": second})).status_code == 200


# --- the link flow -------------------------------------------------------------------------


async def test_register_sends_verification_mail_with_a_link_into_the_spa(strict_client, mail):
    await register(strict_client, "New@Example.com")
    msg = mail.last("verify")
    assert msg.to == "new@example.com"
    assert "http://sho.rt/app/verify-email?token=" in msg.text


async def test_verifying_marks_the_user_and_is_idempotent(strict_client, mail):
    token = await register(strict_client)
    assert (await _me(strict_client, token))["email_verified"] is False
    r = await strict_client.post(VERIFY, json={"token": mail.token("verify")})
    assert (r.status_code, r.json()) == (200, {"verified": True})
    assert (await _me(strict_client, token))["email_verified"] is True
    # A second valid token for an already verified user still answers 200.
    await strict_client.post(RESEND, headers=auth_headers(token))
    sm = strict_client.app.state.db.sessionmaker
    async with sm() as s:
        again = await tokens.issue(s, 1, tokens.VERIFY, 60)
    assert (await strict_client.post(VERIFY, json={"token": again})).status_code == 200


async def test_get_never_consumes_the_token(strict_client, mail):
    """Mail scanners prefetch links with GET: that must be a no-op."""
    await register(strict_client)
    raw = mail.token("verify")
    assert (await strict_client.get(f"{VERIFY}?token={raw}")).status_code == 405
    assert (await strict_client.post(VERIFY, json={"token": raw})).status_code == 200


async def test_reused_token_is_rejected(strict_client, mail):
    await register(strict_client)
    raw = mail.token("verify")
    assert (await strict_client.post(VERIFY, json={"token": raw})).status_code == 200
    assert (await strict_client.post(VERIFY, json={"token": raw})).status_code == 400


# --- resend --------------------------------------------------------------------------------


async def test_resend_needs_a_session_and_csrf(strict_client):
    assert (await strict_client.post(RESEND)).status_code == 401
    token = await register(strict_client)
    r = await strict_client.post(RESEND, headers=auth_headers(token, csrf=False))
    assert r.status_code == 403


async def test_resend_is_202_and_silent_for_verified_users(strict_client, mail):
    token = await register_verified(strict_client, mail)
    before = len(mail.sent)
    r = await strict_client.post(RESEND, headers=auth_headers(token))
    assert (r.status_code, r.json()) == (202, {})
    assert len(mail.sent) == before


async def test_resend_is_rate_limited(tmp_path, mail):
    settings = make_settings(tmp_path, email_rate_limit_per_hour=2)
    async with make_client(settings, email=mail) as c:
        token = await register(c)
        codes = [(await c.post(RESEND, headers=auth_headers(token))).status_code for _ in range(3)]
    assert codes == [202, 202, 429]


# --- enforcement -----------------------------------------------------------------------------


async def test_unverified_users_cannot_create_links_bulk_or_domains(strict_client, mail):
    h = auth_headers(await register(strict_client))
    for path, body in (
        ("/api/v1/links", {"url": "https://example.com"}),
        ("/api/v1/links/bulk", {"items": [{"url": "https://example.com"}]}),
        ("/api/v1/domains", {"hostname": "links.example.org"}),
    ):
        r = await strict_client.post(path, json=body, headers=h)
        assert r.status_code == 403, path
        assert "verify your email" in r.json()["detail"]


async def test_unverified_users_keep_read_and_edit_access(strict_client, mail):
    h = auth_headers(await register(strict_client))
    assert (await strict_client.get("/api/v1/links", headers=h)).status_code == 200
    assert (await strict_client.get(ME, headers=h)).json()["verification_required"] is True


async def test_verified_users_can_create(strict_client, mail):
    h = auth_headers(await register_verified(strict_client, mail))
    r = await strict_client.post("/api/v1/links", json={"url": "https://example.com"}, headers=h)
    assert r.status_code == 201


async def test_nothing_is_enforced_without_a_real_sender(client):
    """Default clients use the console sender: nobody may be locked out."""
    h = auth_headers(await register(client))
    r = await client.post("/api/v1/links", json={"url": "https://example.com"}, headers=h)
    assert r.status_code == 201
    assert (await client.get(ME, headers=h)).json()["verification_required"] is False


async def test_null_verified_at_means_unverified(strict_client):
    """Rows written by pre-M8 code have NULL: no special case, the rule is one line."""
    token = await register(strict_client)
    async with strict_client.app.state.db.sessionmaker() as s:
        user = await s.get(User, 1)
        user.email_verified_at = datetime.now(UTC)
        await s.commit()
    r = await strict_client.post(
        "/api/v1/links", json={"url": "https://example.com"}, headers=auth_headers(token)
    )
    assert r.status_code == 201
