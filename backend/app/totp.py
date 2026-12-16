"""TOTP two-factor authentication: secrets, code checks, recovery codes, the `shrt_mfa` cookie.

Storage and what happens when SECRET_KEY rotates:
- The TOTP seed is stored Fernet-encrypted with a key derived from SECRET_KEY (`crypto`), so
  a database dump alone does not let anyone generate codes.
- After a rotation the seed can no longer be decrypted. We FAIL CLOSED: TOTP codes are
  rejected (and a line is logged), never "treated as no 2FA". Recovery codes are hashed
  without SECRET_KEY, so they still work and the user can log in, then turn 2FA off and on
  again to get a new seed. `shrt_mfa` and session cookies also stop verifying.

Replay guard: an accepted code is valid for about 90 seconds (the current step plus one
either side for clock drift), so a code someone shoulders-surfed or a proxy logged could be
reused. We store the last accepted time step per user and accept only a LARGER one, with a
single atomic UPDATE so two simultaneous submissions of the same code cannot both pass.
"""

import hashlib
import hmac
import logging
import re
import secrets
import time
from datetime import UTC, datetime

import jwt
import pyotp
import segno
from fastapi import Request, Response
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from . import auth, crypto
from .config import MFA_PENDING_TTL_SECONDS, Settings
from .models import RecoveryCode, User

log = logging.getLogger("shrt.account")

STEP_SECONDS = 30
DRIFT_STEPS = 1  # accept the previous and next step: phone clocks are rarely exact
RECOVERY_CODE_COUNT = 10
MFA_COOKIE = "shrt_mfa"
MFA_COOKIE_PATH = "/api/v1/auth/login"  # only the second login step ever needs it
_TOTP_RE = re.compile(r"[0-9]{6}")  # not \d: that also matches non-ASCII digits


# --- the secret ----------------------------------------------------------------------------

def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(settings: Settings, secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=settings.totp_issuer)


def qr_data_uri(uri: str) -> str:
    """The otpauth URI as an inline SVG image, so the page needs no second request."""
    return segno.make(uri, error="m").svg_data_uri(scale=6, border=2)


def stored_secret(settings: Settings, user: User) -> str | None:
    """The user's plaintext seed, or None when absent or undecryptable (rotated SECRET_KEY)."""
    if user.totp_secret_enc is None:
        return None
    secret = crypto.decrypt_secret(settings.secret_key, user.totp_secret_enc)
    if secret is None:
        log.error("TOTP secret of user %s cannot be decrypted (SECRET_KEY rotated?)", user.id)
    return secret


# --- checking a code -----------------------------------------------------------------------

def matching_step(secret: str, code: str, now: float | None = None) -> int | None:
    """The time step whose code equals `code`, within the drift window; None if none does.
    Checked step by step (not `TOTP.verify`) because the replay guard needs to know WHICH
    step matched. Every candidate is compared in constant time."""
    if not _TOTP_RE.fullmatch(code):
        return None
    totp = pyotp.TOTP(secret, interval=STEP_SECONDS)
    current = int((time.time() if now is None else now) // STEP_SECONDS)
    found: int | None = None
    for step in range(current - DRIFT_STEPS, current + DRIFT_STEPS + 1):
        if hmac.compare_digest(totp.at(step * STEP_SECONDS), code):
            found = step
    return found


async def claim_step(s: AsyncSession, user_id: int, step: int) -> bool:
    """Record `step` as used, only if it is newer than the last accepted one. One atomic
    UPDATE: of two concurrent submissions of the same code exactly one sees rowcount 1."""
    result = await s.execute(
        update(User)
        .where(User.id == user_id, (User.totp_last_step.is_(None)) | (User.totp_last_step < step))
        .values(totp_last_step=step)
    )
    await s.commit()
    return result.rowcount == 1


async def check_totp(settings: Settings, s: AsyncSession, user: User, code: str) -> bool:
    secret = stored_secret(settings, user)
    if secret is None:
        return False
    step = matching_step(secret, code)
    return step is not None and await claim_step(s, user.id, step)


# --- recovery codes ------------------------------------------------------------------------

def normalize_recovery(code: str) -> str:
    return code.replace("-", "").replace(" ", "").strip().lower()


def _recovery_hash(code: str) -> str:
    # SHA-256 is enough: 64 random bits per code, single use, and the attempt rate limit makes
    # online guessing hopeless. (Same reasoning as tokens.py.)
    return hashlib.sha256(normalize_recovery(code).encode()).hexdigest()


def format_recovery(raw: str) -> str:
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


async def replace_recovery_codes(s: AsyncSession, user_id: int) -> list[str]:
    """Delete the user's recovery codes and create a fresh set. Returns them for display
    (this is the only time they exist in plaintext). Does not commit."""
    await s.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
    raws = [secrets.token_hex(8) for _ in range(RECOVERY_CODE_COUNT)]
    s.add_all(RecoveryCode(user_id=user_id, code_hash=_recovery_hash(r)) for r in raws)
    return [format_recovery(r) for r in raws]


async def check_recovery(s: AsyncSession, user_id: int, code: str) -> bool:
    """Spend a recovery code (atomic, single use)."""
    result = await s.execute(
        update(RecoveryCode)
        .where(
            RecoveryCode.user_id == user_id, RecoveryCode.code_hash == _recovery_hash(code),
            RecoveryCode.used_at.is_(None),
        )
        .values(used_at=datetime.now(UTC))
    )
    await s.commit()
    return result.rowcount == 1


async def check_second_factor(settings: Settings, s: AsyncSession, user: User, code: str) -> bool:
    """A 6-digit authenticator code, or else a recovery code."""
    code = code.strip()
    if _TOTP_RE.fullmatch(code):
        return await check_totp(settings, s, user, code)
    return await check_recovery(s, user.id, code)


# --- the pending-login cookie --------------------------------------------------------------

def _mfa_key(settings: Settings) -> bytes:
    # A different derived key than the session JWT's, so neither cookie can stand in for the
    # other even though both are HS256 JWTs.
    return crypto.derive_key(settings.secret_key, crypto.MFA_COOKIE_PURPOSE)


def set_mfa_cookie(response: Response, user: User, settings: Settings) -> None:
    now = int(time.time())
    token = jwt.encode(
        {
            "sub": str(user.id), "iat": now, "exp": now + MFA_PENDING_TTL_SECONDS, "typ": "mfa",
            "gen": user.session_gen,
        },
        _mfa_key(settings), algorithm="HS256",
    )
    response.set_cookie(
        MFA_COOKIE, token, max_age=MFA_PENDING_TTL_SECONDS, path=MFA_COOKIE_PATH,
        httponly=True, samesite="lax", secure=settings.cookie_secure,
    )


def clear_mfa_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        MFA_COOKIE, path=MFA_COOKIE_PATH, httponly=True, samesite="lax",
        secure=settings.cookie_secure,
    )


def read_mfa_cookie(request: Request, settings: Settings) -> tuple[int, int, int | None] | None:
    """(user id, issued-at, gen) from a valid `shrt_mfa` cookie, else None. `gen` is None when
    the claim is present but not an int; a missing one is 0 (cookie from before session_gen)."""
    token = request.cookies.get(MFA_COOKIE)
    if not token:
        return None
    try:
        payload = jwt.decode(
            token, _mfa_key(settings), algorithms=["HS256"],
            options={"require": ["sub", "exp", "iat"]},
        )
        if payload.get("typ") != "mfa":
            return None
        return int(payload["sub"]), int(payload["iat"]), auth.claim_gen(payload)
    except (jwt.InvalidTokenError, ValueError, TypeError):
        return None
