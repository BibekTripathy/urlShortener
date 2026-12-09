"""Regression tests for bugs found in the M8 bug hunt (one test per bug, see DEVLOG)."""

import pyotp
from conftest import PASSWORD, RecordingSender, make_client, make_settings, register
from sqlalchemy import select

from app import totp
from app.models import User

BOSS = "boss@example.com"


async def _is_admin(app, email: str) -> bool:
    async with app.state.db.sessionmaker() as s:
        return await s.scalar(select(User.is_admin).where(User.email == email))


async def test_unverified_admin_email_is_not_promoted(tmp_path):
    """Anyone can register an address listed in ADMIN_EMAILS before its owner does. With
    email verification on, the admin flag must wait until the mailbox is proven."""
    settings = make_settings(tmp_path, admin_emails=BOSS)
    mail = RecordingSender()
    async with make_client(settings, email=mail) as c:
        await register(c, BOSS)
        assert await _is_admin(c.app, BOSS) is False  # squatter: unverified
        r = await c.post("/api/v1/auth/verify-email", json={"token": mail.token("verify")})
        assert r.status_code == 200
        r = await c.post("/api/v1/auth/login", json={"email": BOSS, "password": PASSWORD})
        assert r.status_code == 200, r.text
        assert await _is_admin(c.app, BOSS) is True  # the mailbox owner, after verifying


async def test_non_ascii_digits_are_not_a_totp_code():
    """`\\d` in a str pattern matches any Unicode decimal digit; `hmac.compare_digest` raises
    TypeError for a non-ASCII str, so such a "code" turned a failed login into a 500."""
    secret = pyotp.random_base32()
    arabic_indic = "\u0661\u0662\u0663\u0664\u0665\u0666"
    assert totp.matching_step(secret, arabic_indic) is None
