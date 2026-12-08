"""Single-use emailed tokens (email verification and password reset).

Design, in one place so it can be explained:
- The raw token is 32 random bytes (`secrets.token_urlsafe(32)`, 256 bits). It exists only in
  the email; the database stores its SHA-256. A leaked database therefore holds no usable
  links.
- SHA-256 and not Argon2: Argon2 exists to slow down guessing of LOW-entropy secrets
  (passwords). A 256-bit random token cannot be guessed at any speed, so a slow hash would
  only add latency to every click on a link.
- Single use is enforced by ONE atomic `UPDATE ... WHERE used_at IS NULL AND expires_at > now`
  and by checking its result. A read-then-write would let two concurrent clicks both win.
- Issuing a new token invalidates the user's older unused tokens of that kind, so only the
  newest emailed link works (a forgotten, older reset link in someone's inbox goes dead).
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import UserToken

VERIFY, RESET = "verify", "reset"


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


async def issue(s: AsyncSession, user_id: int, kind: str, ttl_seconds: int) -> str:
    """Create a token for `user_id`, retiring their older unused ones. Returns the RAW token
    (to put in the email); it cannot be recovered from the database afterwards."""
    now = datetime.now(UTC)
    await retire_all(s, user_id, kind)
    raw = secrets.token_urlsafe(32)
    s.add(UserToken(
        user_id=user_id, kind=kind, token_hash=hash_token(raw),
        expires_at=now + timedelta(seconds=ttl_seconds),
    ))
    await s.commit()
    return raw


async def consume(s: AsyncSession, raw: str, kind: str) -> int | None:
    """Use up a token. Returns its user id, or None for an unknown, used or expired token
    (callers must not distinguish these cases to the client)."""
    now = datetime.now(UTC)
    row = (await s.execute(
        update(UserToken)
        .where(
            UserToken.token_hash == hash_token(raw), UserToken.kind == kind,
            UserToken.used_at.is_(None), UserToken.expires_at > now,
        )
        .values(used_at=now)
        .returning(UserToken.user_id)
    )).first()
    await s.commit()
    return row[0] if row else None


async def retire_all(s: AsyncSession, user_id: int, kind: str) -> None:
    """Mark every unused token of `kind` used (a newer link replaces older ones; a reset
    kills the other reset links). Does not commit: the caller commits with its own change."""
    await s.execute(
        update(UserToken)
        .where(UserToken.user_id == user_id, UserToken.kind == kind, UserToken.used_at.is_(None))
        .values(used_at=datetime.now(UTC))
    )
