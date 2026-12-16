"""Password hashing (Argon2) and session tokens (JWT HS256 in an httpOnly cookie)."""

import asyncio
from datetime import UTC, datetime, timedelta
from functools import cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

COOKIE_NAME = "shrt_session"
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "XMLHttpRequest"
MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
ALGORITHM = "HS256"

_hasher = PasswordHasher()


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def hash_password(password: str) -> str:
    # Argon2 is deliberately slow and CPU-bound: keep it off the event loop.
    return await asyncio.to_thread(_hasher.hash, password)


def _verify(hashed: str, password: str) -> bool:
    try:
        return _hasher.verify(hashed, password)
    except (VerificationError, InvalidHashError):
        return False


async def verify_password(hashed: str, password: str) -> bool:
    return await asyncio.to_thread(_verify, hashed, password)


@cache
def _dummy_hash() -> str:
    return _hasher.hash("dummy-password-for-timing")


async def verify_dummy(password: str) -> None:
    """Spend the same time as a real verify, so unknown emails aren't distinguishable."""
    await verify_password(await asyncio.to_thread(_dummy_hash), password)


def create_token(user_id: int, secret: str, days: int, gen: int = 0) -> str:
    """`gen` is the user's `session_gen`: a later revocation bumps it and so kills this cookie."""
    now = datetime.now(UTC)
    payload = {"sub": str(user_id), "iat": now, "exp": now + timedelta(days=days), "gen": gen}
    return jwt.encode(payload, secret, algorithm=ALGORITHM)


def claim_gen(payload: dict) -> int | None:
    """The `gen` claim as an int; a missing claim (cookies issued before session_gen existed)
    is 0. None for anything else (a bool is an int to Python, but never a real generation)."""
    if "gen" not in payload:
        return 0
    gen = payload["gen"]
    return gen if isinstance(gen, int) and not isinstance(gen, bool) else None


def decode_session(token: str, secret: str) -> tuple[int, int, int | None] | None:
    """(user id, issued-at epoch seconds, gen) from a valid token; None if expired, tampered
    or malformed. `gen` is None when the claim is present but not an int: reject, don't crash."""
    try:
        payload = jwt.decode(
            token, secret, algorithms=[ALGORITHM], options={"require": ["sub", "exp"]}
        )
        return int(payload["sub"]), int(payload.get("iat", 0)), claim_gen(payload)
    except (jwt.InvalidTokenError, ValueError, TypeError):
        return None


def decode_claims(token: str, secret: str) -> tuple[int, int] | None:
    """(user id, issued-at epoch seconds) from a valid token; None if expired, tampered or
    malformed. The `iat` lets access.py reject sessions issued before a password change."""
    claims = decode_session(token, secret)
    return (claims[0], claims[1]) if claims else None


def decode_token(token: str, secret: str) -> int | None:
    """User id from a valid token; None if expired, tampered or malformed."""
    claims = decode_claims(token, secret)
    return claims[0] if claims else None
