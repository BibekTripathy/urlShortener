"""The wording of the account emails. Sending is `email.send_in_background`; building (and
HTML-escaping) is `email.build`; this module only holds the texts and the link paths."""

from typing import TYPE_CHECKING

from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession

from . import email, tokens
from .config import RESET_TOKEN_TTL_SECONDS, VERIFY_TOKEN_TTL_SECONDS, Settings
from .email import Email
from .models import User

if TYPE_CHECKING:
    from .context import AppContext

VERIFY_PATH = "/app/verify-email"
RESET_PATH = "/app/reset-password"


def verify_email(settings: Settings, to: str, token: str) -> Email:
    hours = VERIFY_TOKEN_TTL_SECONDS // 3600
    return email.build(
        "verify", to, "Confirm your email address",
        [
            "Confirm this address to finish setting up your account.",
            f"The link works once and expires in {hours} hours.",
        ],
        ("Confirm email", email.link_url(settings, VERIFY_PATH, token=token)),
    )


async def send_verification(
    ctx: "AppContext", s: AsyncSession, background: BackgroundTasks, user: User
) -> None:
    """Issue a verify token and queue the mail (after the response)."""
    token = await tokens.issue(s, user.id, tokens.VERIFY, VERIFY_TOKEN_TTL_SECONDS)
    email.send_in_background(
        background, ctx.email, verify_email(ctx.settings, user.email, token)
    )


def reset_email(settings: Settings, to: str, token: str) -> Email:
    minutes = RESET_TOKEN_TTL_SECONDS // 60
    return email.build(
        "reset", to, "Reset your password",
        [
            ("Someone asked to reset the password of this account. If it was you, use the "
             f"button below. The link works once and expires in {minutes} minutes."),
            "If it was not you, ignore this email: your password stays as it is.",
        ],
        ("Choose a new password", email.link_url(settings, RESET_PATH, token=token)),
    )


def password_changed_email(to: str) -> Email:
    return email.build(
        "password_changed", to, "Your password was changed",
        [
            ("The password of your account was just changed and every other session was "
             "logged out."),
            "If this was not you, reset your password right away.",
        ],
    )


def totp_enabled_email(to: str) -> Email:
    return email.build(
        "2fa_enabled", to, "Two-factor authentication is on",
        ["Two-factor authentication was turned on for your account.",
         "If this was not you, change your password immediately."],
    )


def totp_disabled_email(to: str) -> Email:
    return email.build(
        "2fa_disabled", to, "Two-factor authentication is off",
        ["Two-factor authentication was turned off for your account.",
         "If this was not you, change your password immediately."],
    )
