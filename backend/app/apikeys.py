"""API keys: generation, hashing, parsing and scope helpers (no I/O; routes live elsewhere).

Format: `shrt_<prefix>_<secret>`
- `prefix`  = 8 random hex chars. Not secret: the UI shows it so a user can tell keys apart.
  Hex has no `_`, so `split("_", 2)` cuts the key unambiguously even though the secret
  (urlsafe base64) may itself contain `_`.
- `secret`  = 32 random bytes, urlsafe base64 (43 chars): 256 bits of entropy.

Why a plain SHA-256 is enough here, when passwords need Argon2: a slow, salted hash exists
to make guessing a LOW-entropy secret expensive after a database leak. A 256-bit random key
cannot be guessed at any speed, so a fast hash already makes a leaked table useless, and the
speed is a feature: every API request hashes the presented key and looks it up by the unique
`key_hash` index (no per-row salt, so no table scan, and no timing-sensitive comparison).
"""

import hashlib
import secrets

KEY_PREFIX = "shrt"
_PREFIX_HEX_LEN = 8  # 4 random bytes


def generate() -> tuple[str, str, str]:
    """A fresh key: (full_key, prefix, sha256_hex). The full key is shown to the user once
    and never stored."""
    prefix = secrets.token_hex(_PREFIX_HEX_LEN // 2)
    full = f"{KEY_PREFIX}_{prefix}_{secrets.token_urlsafe(32)}"
    return full, prefix, hash_key(full)


def hash_key(full_key: str) -> str:
    return hashlib.sha256(full_key.encode()).hexdigest()


def parse(token: str) -> str | None:
    """The key's hash when `token` is shaped like one of ours, else None. Rejecting
    malformed tokens up front saves a DB lookup for garbage (and for cookie-JWTs sent by
    mistake)."""
    parts = token.split("_", 2)
    if len(parts) != 3 or parts[0] != KEY_PREFIX:
        return None
    prefix, secret = parts[1], parts[2]
    if len(prefix) != _PREFIX_HEX_LEN or not secret or len(token) > 128:
        return None
    return hash_key(token)


def join_scopes(scopes: list[str] | set[str]) -> str:
    """Stored form: sorted, de-duplicated, space-separated (deterministic for tests)."""
    return " ".join(sorted(set(scopes)))


def split_scopes(stored: str) -> list[str]:
    return stored.split()


def has_scope(stored: str, scope: str) -> bool:
    return scope in stored.split()

